"""Build parameters resolved from the spec, with the origin of every value recorded.

Priority per parameter: user override > spec value (callout) > measured on a section profile >
default. Defaults and estimated values are listed in the export report.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

from ..spec import Spec, Status


@dataclass
class BuildParams:
    base_thickness: float = 3.0
    lug_depth: float = 3.0
    shank_lug_depth: float = 3.0
    draft_deg: float = 0.0
    edge_margin: float = 1.0  # lugs are clipped to the outline inset by this much
    toe_spring: float | None = None  # None = from the side profile
    heel_lift: float | None = None  # None = from the side profile
    wall_height: float = 0.0  # sidewall above the base (0 = no sidewall)
    wall_thickness: float = 2.0
    flare_out: float = 0.0
    logo_depth: float = 0.5  # recess depth of the logo pad (positive number)
    regions_as_lugs: bool = False  # treat single-face closed regions as lugs too
    stations: int = 60
    mesh_tolerance: float = 0.1
    sources: dict[str, str] = field(default_factory=dict)  # param -> where it came from

    def as_dict(self) -> dict:
        return asdict(self)


def _from_value(sv) -> float | None:
    if sv is None or sv.value is None or sv.status == Status.missing:
        return None
    return abs(float(sv.value))


def resolve_params(spec: Spec, overrides: dict | None = None) -> BuildParams:
    p = BuildParams()
    src: dict[str, str] = {}
    t = spec.thicknesses

    def measured(key: str) -> float | None:
        vals = [
            s.measured[key].value
            for s in spec.sections
            if key in s.measured and s.measured[key].value
        ]
        return float(vals[0]) if vals else None

    for name, sv, mkey, default in (
        ("base_thickness", t.base_thickness, "base_thickness", 3.0),
        ("lug_depth", t.lug_depth, "lug_depth", 3.0),
    ):
        v = _from_value(sv)
        if v is not None:
            st = sv.status.value
            setattr(p, name, v)
            src[name] = f"spec ({st}, {sv.provenance[0].method.value if sv.provenance else '?'})"
        elif (m := measured(mkey)) is not None:
            setattr(p, name, round(m, 2))
            src[name] = "measured on section profile (estimated)"
        else:
            setattr(p, name, default)
            src[name] = "DEFAULT (not in spec)"
    v = _from_value(t.shank_lug_depth)
    if v is not None:
        p.shank_lug_depth, src["shank_lug_depth"] = v, f"spec ({t.shank_lug_depth.status.value})"
    else:
        p.shank_lug_depth, src["shank_lug_depth"] = p.lug_depth, "= lug_depth"
    v = _from_value(t.flare_out)
    if v is not None:
        p.flare_out, src["flare_out"] = v, f"spec ({t.flare_out.status.value})"
    else:
        src["flare_out"] = "0 (not in spec)"
    # sidewall: only when a transverse section shows walls clearly taller than the base
    walls = []
    for s in spec.sections:
        if (
            s.orientation == "transverse"
            and "max_thickness" in s.measured
            and s.measured["max_thickness"].value
        ):
            walls.append(s.measured["max_thickness"].value - p.base_thickness)
    if walls and max(walls) >= 3.0:
        p.wall_height = round(min(25.0, max(walls)), 1)
        src["wall_height"] = "measured on transverse section profiles (estimated, clamped to 25 mm)"
        v = _from_value(t.wall_thickness)
        if v is not None:
            p.wall_thickness, src["wall_thickness"] = v, f"spec ({t.wall_thickness.status.value})"
        else:
            src["wall_thickness"] = "DEFAULT 2.0"
    else:
        src["wall_height"] = "0 (no transverse section with walls)"
    if spec.logos and spec.logos[0].depth.value is not None:
        p.logo_depth = abs(float(spec.logos[0].depth.value))
        src["logo_depth"] = "spec"
    else:
        src["logo_depth"] = "DEFAULT 0.5 recess"
    src.setdefault("draft_deg", "default 0")
    src.setdefault("edge_margin", "default 1.0")
    for k, v in (overrides or {}).items():
        if v is None:
            continue
        if not hasattr(p, k):
            raise ValueError(f"unknown build parameter {k!r}")
        setattr(p, k, v)
        src[k] = "user override"
    # the logo recess must stay inside the base
    p.logo_depth = min(p.logo_depth, 0.5 * p.base_thickness)
    p.sources = src
    return p
