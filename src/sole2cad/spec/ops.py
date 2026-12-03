"""Edits the review UI makes to a spec: confirm/set values, rescale, recompute derived data,
and the export gate (required values)."""

from __future__ import annotations

import math
import re

import numpy as np

from .provenance import confirmed
from .schema import ScaleMethod, Spec, SpecValue, Status

REQUIRED = ("outline", "scale", "thicknesses.base_thickness")


# --------------------------------------------------------------------------- paths


def _resolve(obj, path: str):
    """Walk a dotted path with [i] indexes ("sections[0].measured.base_thickness")."""
    parts = re.findall(r"[^.\[\]]+|\[\d+\]", path)
    parent, key = None, None
    cur = obj
    for p in parts:
        parent = cur
        if p.startswith("["):
            key = int(p[1:-1])
            cur = cur[key]
        elif isinstance(cur, dict):
            key = p
            cur = cur[p]
        else:
            key = p
            cur = getattr(cur, p)
    return parent, key, cur


def get_value(spec: Spec, path: str) -> SpecValue:
    _, _, v = _resolve(spec, path)
    if not isinstance(v, SpecValue):
        raise KeyError(f"{path} is not a SpecValue")
    return v


def set_value(
    spec: Spec,
    path: str,
    value: float | None,
    unit: str | None = None,
    note: str = "set in review UI",
) -> SpecValue:
    """User entry: status=confirmed, method=manual (or missing when value is None)."""
    parent, key, cur = _resolve(spec, path)
    if not isinstance(cur, SpecValue):
        raise KeyError(f"{path} is not a SpecValue")
    if value is None:
        new = SpecValue(unit=unit or cur.unit, status=Status.missing, raw=cur.raw)
    else:
        new = confirmed(float(value), unit=unit or cur.unit, note=note)
        new.raw = cur.raw
    if isinstance(parent, (dict, list)):
        parent[key] = new
    else:
        setattr(parent, key, new)
    return new


# --------------------------------------------------------------------------- derived data


def recompute_measures(spec: Spec) -> None:
    """Outline length / widths from the (possibly edited) outline points."""
    from ..extract.raster import outline_measures

    if spec.outline is None or len(spec.outline.points) < 3:
        return
    pts = np.asarray(spec.outline.points, dtype=np.float64)
    meas = outline_measures(pts)
    st = Status.confirmed if spec.outline.status == Status.confirmed else Status.estimated
    m = spec.outline.measures

    def put(name, val):
        sv = getattr(m, name)
        if sv.status == Status.confirmed and st != Status.confirmed:
            return
        sv.value = round(float(val), 4)
        sv.status = st
        if st == Status.confirmed:
            sv.confidence = 1.0

    put("overall_length", meas["length"][0])
    for key, wname, xname in (
        ("ball", "ball_width", "ball_x"),
        ("waist", "waist_width", "waist_x"),
        ("heel", "heel_width", "heel_x"),
    ):
        put(wname, meas[key][0])
        put(xname, meas[key][1])


def _scale_pts(pts, f):
    return [(round(x * f, 4), round(y * f, 4)) for x, y in pts]


def _scale_sv(sv: SpecValue, f: float) -> None:
    if sv.value is not None and sv.unit == "mm":
        sv.value = round(sv.value * f, 4)


def rescale_spec(spec: Spec, factor: float) -> None:
    """Scale every geometric quantity measured from the drawing by `factor` (about the plan
    origin: heel back point, axis). Callout values (typed numbers) are not touched."""
    f = float(factor)
    if not (f > 0 and math.isfinite(f)):
        raise ValueError("scale factor must be positive")
    if spec.outline:
        spec.outline.points = _scale_pts(spec.outline.points, f)
        for name in type(spec.outline.measures).model_fields:
            _scale_sv(getattr(spec.outline.measures, name), f)
    for lst in (spec.tread.lugs, spec.tread.recesses, spec.tread.regions):
        for r in lst:
            r.polygon = _scale_pts(r.polygon, f)
            if r.inner_polygon:
                r.inner_polygon = _scale_pts(r.inner_polygon, f)
            r.area_mm2 = round(r.area_mm2 * f * f, 3)
    for z in spec.material_zones:
        z.polygon = _scale_pts(z.polygon, f)
        if z.location:
            z.location = (z.location[0] * f, z.location[1] * f)
    for lg in spec.logos:
        lg.polygon = _scale_pts(lg.polygon, f)
        if lg.position:
            lg.position = (lg.position[0] * f, lg.position[1] * f)
        if lg.size:
            lg.size = (lg.size[0] * f, lg.size[1] * f)
    for s in spec.sections:
        s.profile = _scale_pts(s.profile, f)
        s.line_path = _scale_pts(s.line_path, f)
        if s.line_start:
            s.line_start = (s.line_start[0] * f, s.line_start[1] * f)
        if s.line_end:
            s.line_end = (s.line_end[0] * f, s.line_end[1] * f)
        for mv in s.measured.values():  # measured on the drawing -> scales
            _scale_sv(mv, f)
    sp = spec.side_profile
    if sp:
        sp.bottom_curve = _scale_pts(sp.bottom_curve, f)
        if sp.top_curve:
            sp.top_curve = _scale_pts(sp.top_curve, f)
        for name in (
            "toe_spring",
            "heel_lift",
            "heel_stack",
            "forefoot_stack",
            "drop",
            "rocker_apex_x",
        ):
            _scale_sv(getattr(sp, name), f)
    for v in spec.views:
        if v.transform is not None:
            t = v.transform
            for k in "abcdef":
                setattr(t, k, getattr(t, k) * f)
    for sc in spec.scales:
        sc.mm_per_unit = sc.mm_per_unit * f
    # thickness values measured on profiles (not typed callouts) scale too
    for name in type(spec.thicknesses).model_fields:
        if name == "extras":
            continue
        sv = getattr(spec.thicknesses, name)
        if sv.provenance and sv.provenance[0].method.value == "derived":
            _scale_sv(sv, f)


def plan_mm_per_px(spec: Spec) -> float | None:
    bottom = next(
        (v for v in spec.views if v.type.value == "bottom" and v.transform is not None), None
    )
    if bottom is None:
        return None
    t = bottom.transform
    return math.sqrt(abs(t.a * t.e - t.b * t.d))


def apply_manual_scale(spec: Spec, p1, p2, distance_mm: float) -> float:
    """Two page-pixel points + known distance -> rescale. Returns the factor applied."""
    cur = plan_mm_per_px(spec)
    if cur is None:
        raise ValueError("no plan view transform to scale")
    d_px = math.dist(p1, p2)
    if d_px <= 0:
        raise ValueError("the two points coincide")
    factor = (float(distance_mm) / d_px) / cur
    rescale_spec(spec, factor)
    if spec.scales:
        s = spec.scales[0]
        s.method = ScaleMethod.manual
        s.status = Status.confirmed
        s.confidence = 1.0
        s.reference = (
            f"manual (review UI): {distance_mm:g} mm between {tuple(p1)} and {tuple(p2)} px"
        )
    _clear_scale_warnings(spec)
    _lift_measure_confidence(spec, spec.scales[0].confidence if spec.scales else 0.6)
    return factor


def apply_target_length(
    spec: Spec, length_mm: float, reference: str, method: ScaleMethod = ScaleMethod.size_table
) -> float:
    if spec.outline is None:
        raise ValueError("no outline to scale")
    cur = spec.outline.measures.overall_length.value or max(p[0] for p in spec.outline.points)
    factor = float(length_mm) / float(cur)
    rescale_spec(spec, factor)
    if spec.scales:
        s = spec.scales[0]
        s.method = method
        s.status = Status.estimated if method == ScaleMethod.size_table else Status.confirmed
        s.confidence = 0.6 if method == ScaleMethod.size_table else 1.0
        s.reference = reference
    _clear_scale_warnings(spec)
    _lift_measure_confidence(spec, spec.scales[0].confidence if spec.scales else 0.6)
    return factor


def _lift_measure_confidence(spec: Spec, conf: float) -> None:
    """Outline measures were low-confidence only because the scale was assumed; once a scale
    is set they are as trustworthy as that scale (the shape itself was traced)."""
    if spec.outline is None:
        return
    for name in type(spec.outline.measures).model_fields:
        sv = getattr(spec.outline.measures, name)
        if sv.value is not None and sv.status != Status.confirmed:
            sv.confidence = round(max(sv.confidence, conf), 3)


def _clear_scale_warnings(spec: Spec) -> None:
    spec.warnings = [
        w for w in spec.warnings if "NO SCALE REFERENCE" not in w and "scale assumed" not in w
    ]


# --------------------------------------------------------------------------- export gate


def required_missing(spec: Spec) -> list[str]:
    """Values without which an export is refused. Everything else may be estimated."""
    out = []
    if spec.outline is None or len(spec.outline.points) < 3:
        out.append("outline")
    s = spec.scales[0] if spec.scales else None
    if s is None or (s.method == ScaleMethod.assumed and "default outsole length" in s.reference):
        out.append("scale")
    if spec.thicknesses.base_thickness.value is None:
        out.append("thicknesses.base_thickness")
    return out
