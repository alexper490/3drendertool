"""'Estimate missing dimensions': fill every missing value with a reasoned estimate so a
usable CAD starting point can be built without typing each number.

Rules, in order of preference for each value:
  1. measured on the drawing (section profile, side-profile curves, lug footprints);
  2. derived from another value in the spec (e.g. shank lugs = 0.75 x lug depth);
  3. a typical value for athletic outsoles (documented below).

Estimates are status=estimated, method=estimate, with a note saying how each was obtained.
They never overwrite confirmed values or values read from the drawing (OCR / vector / LLM).
Running it again refreshes earlier estimates (so they follow values you have since typed).
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from .provenance import prov
from .schema import Method, ScaleMethod, Spec, SpecValue, Status

# Typical athletic-outsole values (mm unless noted). Sources: common rubber outsole practice
# (road ~2.5-3.5 mm base, trail lugs 3-5 mm) and callouts seen on real tech packs.
TYPICAL = {
    "base_thickness": 3.0,
    "lug_depth_no_lugs": 2.0,
    "recess_depth": -1.0,  # "-1mm (TYP)" convention: negative = recessed
    "wall_thickness": 2.0,
    "sidewall_thickness": 2.0,
    "flare_out": 0.0,
    "typical_feature_size": 1.0,
    "logo_depth": -0.5,
    "toe_spring_frac": 0.045,  # of outsole length (~13 mm on a US M 9)
    "heel_lift": 3.0,
    "heel_stack": 33.0,
    "forefoot_stack": 25.0,
    "rocker_apex_frac": 0.68,
    "default_size": "US M 9",
}


@dataclass
class Filled:
    path: str
    value: float
    unit: str
    note: str
    confidence: float

    def as_dict(self) -> dict:
        return self.__dict__.copy()


def _replaceable(sv: SpecValue | None) -> bool:
    """Missing, or an earlier estimate from this module (refreshed on every run)."""
    if sv is None:
        return True
    if sv.status == Status.missing or sv.value is None:
        return True
    return (
        sv.status == Status.estimated
        and bool(sv.provenance)
        and sv.provenance[0].method == Method.estimate
    )


def _sv(value: float, note: str, conf: float, unit: str = "mm") -> SpecValue:
    return SpecValue(
        value=round(float(value), 3),
        unit=unit,
        status=Status.estimated,
        confidence=conf,
        provenance=[prov("estimate", Method.estimate, confidence=conf, note=note)],
    )


def _num(sv: SpecValue | None) -> float | None:
    if sv is None or sv.value is None or sv.status == Status.missing:
        return None
    return float(sv.value)


def _measured(spec: Spec, key: str, orientation: str | None = None) -> float | None:
    for s in spec.sections:
        if orientation and s.orientation != orientation:
            continue
        v = _num(s.measured.get(key))
        if v:
            return v
    return None


def _interp(curve, x: float) -> float | None:
    if not curve or len(curve) < 2:
        return None
    a = np.asarray(curve, dtype=float)
    a = a[np.argsort(a[:, 0])]
    if x < a[0, 0] or x > a[-1, 0]:
        return None
    return float(np.interp(x, a[:, 0], a[:, 1]))


def _length(spec: Spec) -> float | None:
    if spec.outline is None:
        return None
    v = _num(spec.outline.measures.overall_length)
    if v:
        return v
    xs = [p[0] for p in spec.outline.points]
    return max(xs) - min(xs) if xs else None


def estimate_missing(spec: Spec, cfg=None) -> list[Filled]:
    """Fill missing values in place. Returns what was filled (path, value, note)."""
    out: list[Filled] = []

    def put(obj, attr: str, path: str, value: float | None, note: str, conf: float, unit="mm"):
        if value is None or not math.isfinite(value):
            return
        cur = getattr(obj, attr)
        if not _replaceable(cur):
            return
        setattr(obj, attr, _sv(value, note, conf, unit))
        out.append(Filled(path, round(float(value), 3), unit, note, conf))

    # ---- scale: without it nothing has real size
    from .ops import _lift_measure_confidence, apply_target_length, required_missing

    if "scale" in required_missing(spec) and spec.outline is not None:
        from ..config import Config
        from ..extract.scale import outsole_length_for_size, parse_size

        size = spec.meta.size or parse_size(TYPICAL["default_size"])
        length, why = outsole_length_for_size(size, cfg or Config())
        apply_target_length(spec, length, f"estimated: {why}", ScaleMethod.size_table)
        if spec.meta.size is None:
            spec.meta.size = size
        _lift_measure_confidence(spec, 0.5)
        out.append(
            Filled(
                "scale",
                round(length, 1),
                "mm",
                f"outsole length from size {size.system.value} {size.value:g} ({why})",
                0.5,
            )
        )

    elif spec.scales and "scale" not in required_missing(spec):
        _lift_measure_confidence(spec, spec.scales[0].confidence)

    L = _length(spec) or 290.0
    t = spec.thicknesses

    # ---- lug depth: section measurement > lug footprint size > typical
    lugs = spec.tread.lugs
    if (m := _measured(spec, "lug_depth")) is not None:
        put(t, "lug_depth", "thicknesses.lug_depth", m, "measured on the section profile", 0.6)
    elif lugs:
        d = float(np.median([math.sqrt(max(r.area_mm2, 0.0)) for r in lugs]))
        v = min(5.0, max(3.0, 0.55 * d))
        put(
            t,
            "lug_depth",
            "thicknesses.lug_depth",
            round(v * 2) / 2,
            f"from lug size: 0.55 x median lug width {d:.1f} mm, kept within 3-5 mm",
            0.4,
        )
    else:
        put(
            t,
            "lug_depth",
            "thicknesses.lug_depth",
            TYPICAL["lug_depth_no_lugs"],
            "typical shallow tread (no lugs found)",
            0.25,
        )
    lug = _num(t.lug_depth) or 3.0

    # ---- base thickness: section measurement > proportional to lug depth
    if (m := _measured(spec, "base_thickness")) is not None and 0.8 <= m <= 8:
        put(
            t,
            "base_thickness",
            "thicknesses.base_thickness",
            m,
            "measured on the section profile (25th percentile of rubber thickness)",
            0.6,
        )
    else:
        v = min(4.0, max(2.0, 0.5 * lug)) if lugs else TYPICAL["base_thickness"]
        put(
            t,
            "base_thickness",
            "thicknesses.base_thickness",
            round(v * 2) / 2,
            "typical rubber base, about half the lug depth (2-4 mm)"
            if lugs
            else "typical rubber outsole base",
            0.35,
        )
    base = _num(t.base_thickness) or 3.0

    put(
        t,
        "shank_lug_depth",
        "thicknesses.shank_lug_depth",
        round(0.75 * lug * 2) / 2,
        "0.75 x lug depth (shank lugs are usually shallower)",
        0.35,
    )
    put(
        t,
        "recess_depth",
        "thicknesses.recess_depth",
        max(TYPICAL["recess_depth"], -0.5 * base),
        "typical -1 mm recess, never deeper than half the base",
        0.3,
    )
    put(
        t, "wall_thickness", "thicknesses.wall_thickness", TYPICAL["wall_thickness"], "typical", 0.3
    )
    put(
        t,
        "sidewall_thickness",
        "thicknesses.sidewall_thickness",
        TYPICAL["sidewall_thickness"],
        "typical",
        0.3,
    )
    put(t, "flare_out", "thicknesses.flare_out", TYPICAL["flare_out"], "none drawn: no flare", 0.3)
    put(
        t,
        "typical_feature_size",
        "thicknesses.typical_feature_size",
        TYPICAL["typical_feature_size"],
        "typical 1 mm feature (TYP)",
        0.3,
    )

    # ---- side profile: from the drawn curves where possible
    sp = spec.side_profile
    if sp is not None:
        bc = sp.bottom_curve
        xs = [p[0] for p in bc] if bc else []
        x0, x1 = (min(xs), max(xs)) if xs else (0.0, L)
        put(
            sp,
            "heel_lift",
            "side_profile.heel_lift",
            _interp(bc, x0) if bc else TYPICAL["heel_lift"],
            "bottom curve height at the heel" if bc else "typical heel bevel",
            0.4 if bc else 0.2,
        )
        put(
            sp,
            "toe_spring",
            "side_profile.toe_spring",
            _interp(bc, x1) if bc else TYPICAL["toe_spring_frac"] * L,
            "bottom curve height at the toe" if bc else "typical, 4.5% of outsole length",
            0.4 if bc else 0.2,
        )
        hx, fx = x0 + 0.12 * (x1 - x0), x0 + 0.75 * (x1 - x0)
        hs = fs = None
        if sp.top_curve:
            ht, hb = _interp(sp.top_curve, hx), _interp(bc, hx)
            ft, fb = _interp(sp.top_curve, fx), _interp(bc, fx)
            hs = ht - hb if ht is not None and hb is not None else None
            fs = ft - fb if ft is not None and fb is not None else None
            # the drawn top edge is often the upper / topline, not the sole: keep only
            # plausible sole stacks, otherwise fall back to typical values
            hs = hs if hs is not None and 10.0 <= hs <= 50.0 else None
            fs = fs if fs is not None and 6.0 <= fs <= 40.0 else None
        put(
            sp,
            "heel_stack",
            "side_profile.heel_stack",
            hs if hs and hs > 0 else TYPICAL["heel_stack"],
            "side view: top minus bottom curve at 12% of length"
            if hs and hs > 0
            else "typical running-shoe heel stack (not drawn)",
            0.4 if hs and hs > 0 else 0.15,
        )
        put(
            sp,
            "forefoot_stack",
            "side_profile.forefoot_stack",
            fs if fs and fs > 0 else TYPICAL["forefoot_stack"],
            "side view: top minus bottom curve at 75% of length"
            if fs and fs > 0
            else "typical running-shoe forefoot stack (not drawn)",
            0.4 if fs and fs > 0 else 0.15,
        )
        h, f = _num(sp.heel_stack), _num(sp.forefoot_stack)
        if h is not None and f is not None:
            put(sp, "drop", "side_profile.drop", h - f, "heel stack - forefoot stack", 0.35)
        hl = _num(sp.heel_lift) or 0.0
        pitch = math.degrees(math.atan2(hl, 0.15 * (x1 - x0)))
        put(
            sp,
            "heel_pitch_deg",
            "side_profile.heel_pitch_deg",
            pitch if 0.0 <= pitch <= 15.0 else 5.0,
            "heel lift over the first 15% of length"
            if 0.0 <= pitch <= 15.0
            else "typical 5 deg heel bevel (measured lift implausible)",
            0.3 if 0.0 <= pitch <= 15.0 else 0.15,
            unit="deg",
        )
        put(
            sp,
            "rocker_apex_x",
            "side_profile.rocker_apex_x",
            x0 + TYPICAL["rocker_apex_frac"] * (x1 - x0),
            "typical rocker apex at 68% of length",
            0.25,
        )

    # ---- logos: shallow recess
    for i, lg in enumerate(spec.logos):
        put(
            lg,
            "depth",
            f"logos[{i}].depth",
            max(TYPICAL["logo_depth"], -0.5 * base),
            "typical 0.5 mm logo recess",
            0.3,
        )

    if out and not any("estimate missing" in w for w in spec.warnings):
        spec.warnings.append(
            "ESTIMATED: some dimensions were filled by 'estimate missing dimensions' "
            "(method=estimate). Check them before production."
        )
    return out
