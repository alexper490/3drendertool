"""Shared drawing content for the 2D exporters (DXF, SVG) and the .3dm curve layers.

Plan view at its true position (X, Y). The side profile and section profiles are laid out
below the plan as flat (2D) drawings with labels; the .3dm additionally places them in 3D.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from scipy.interpolate import BSpline

from ..geometry.curves import Nurbs, polygon_nurbs
from ..geometry.solid import BuildResult
from ..spec import Spec, Status


@dataclass
class Item:
    layer: str
    kind: str  # nurbs | poly | text
    nurbs: Nurbs | None = None
    points: np.ndarray | None = None  # (n, 2) for poly / (1, 2) anchor for text
    closed: bool = False
    text: str = ""
    name: str = ""
    height: float = 3.0
    user: dict = field(default_factory=dict)


def eval_nurbs(n: Nurbs, samples: int = 400) -> np.ndarray:
    t0, t1 = n.knots[n.degree], n.knots[-n.degree - 1]
    t = np.linspace(t0, t1, samples)
    return BSpline(n.knots, n.poles, n.degree)(t)


def safe_layer(name: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "_-" else "_" for ch in name.upper())


def build_items(spec: Spec, res: BuildResult) -> list[Item]:
    items: list[Item] = []
    for i, nb in enumerate(res.outline.nurbs):
        items.append(
            Item(
                "OUTLINE",
                "nurbs",
                nurbs=nb,
                closed=nb.closed,
                name=f"outline_{i}",
                user={"spec_id": "outline"},
            )
        )
    used = {lid: (p, d) for lid, p, d in res.lug_polys}
    status = {r.id: r for r in res.lugs}
    for lug in spec.tread.lugs:
        p = used.get(lug.id, (np.asarray(lug.polygon), None))[0]
        r = status.get(lug.id)
        items.append(
            Item(
                "TREAD_LUGS",
                "poly",
                points=np.asarray(p),
                closed=True,
                name=lug.id,
                user={
                    "spec_id": lug.id,
                    "zone": lug.zone or "",
                    "depth_mm": f"{used[lug.id][1]:.2f}" if lug.id in used else "",
                    "build_status": r.status if r else "",
                    "build_note": r.reason if r else "",
                    "status": lug.status.value,
                    "confidence": f"{lug.confidence:.2f}",
                },
            )
        )
        if lug.inner_polygon:
            items.append(
                Item(
                    "TREAD_LUG_TOPS",
                    "poly",
                    points=np.asarray(lug.inner_polygon),
                    closed=True,
                    name=f"{lug.id}_top",
                )
            )
    for reg in spec.tread.regions:
        items.append(
            Item(
                "TREAD_REGIONS",
                "poly",
                points=np.asarray(reg.polygon),
                closed=True,
                name=reg.id,
                user={"spec_id": reg.id, "status": reg.status.value},
            )
        )
    for rid, p, depth in res.recess_polys:
        items.append(
            Item(
                "RECESSES",
                "poly",
                points=p,
                closed=True,
                name=rid,
                user={"depth_mm": f"{depth:.2f}"},
            )
        )
    for z in spec.material_zones:
        lay = f"MATERIAL_{safe_layer(z.material)}"
        if len(z.polygon) >= 3:
            items.append(
                Item(
                    lay,
                    "poly",
                    points=np.asarray(z.polygon),
                    closed=True,
                    name=z.id,
                    user={"spec_id": z.id, "material": z.material, "label": z.label or ""},
                )
            )
        elif z.location is not None:
            items.append(
                Item(
                    lay,
                    "text",
                    points=np.asarray([z.location]),
                    text=z.material,
                    name=z.id,
                    height=2.5,
                )
            )
    if res.logo_poly is not None:
        items.append(
            Item(
                "LOGO",
                "poly",
                points=res.logo_poly,
                closed=True,
                name="logo",
                user={"recess_mm": f"{res.params.logo_depth:.2f}"},
            )
        )
    # section lines on the plan
    for s in spec.sections:
        if s.line_path:
            p = np.asarray(s.line_path)
            items.append(
                Item(
                    "SECTION_LINES",
                    "poly",
                    points=p,
                    closed=False,
                    name=f"section_line_{s.label}",
                    user={"section": s.label, "orientation": s.orientation},
                )
            )
            items.append(
                Item(
                    "SECTION_LINES",
                    "text",
                    points=p[:1],
                    text=s.label[:1],
                    name=f"label_{s.label}",
                    height=5.0,
                )
            )
    # laid-out profiles below the plan
    pts = np.asarray(spec.outline.points)
    ymin = float(pts[:, 1].min())
    oy = ymin - 25.0
    rk = res.rocker
    items.append(
        Item(
            "SIDE_PROFILE",
            "text",
            points=np.array([[0.0, oy + 5]]),
            text="SIDE PROFILE (X, Z)",
            height=4.0,
        )
    )
    oy -= 45.0
    xs = np.linspace(0, res.length, 200)
    items.append(
        Item(
            "SIDE_PROFILE",
            "poly",
            points=np.column_stack([xs, oy + rk.z(xs)]),
            name="rocker_ground",
            user={"note": "ground contact curve used for the solid"},
        )
    )
    if spec.side_profile is not None:
        b = np.asarray(spec.side_profile.bottom_curve)
        items.append(
            Item(
                "SIDE_PROFILE",
                "poly",
                points=np.column_stack([b[:, 0], oy + b[:, 1]]),
                name="side_bottom_drawn",
            )
        )
        if spec.side_profile.top_curve:
            t = np.asarray(spec.side_profile.top_curve)
            items.append(
                Item(
                    "SIDE_PROFILE",
                    "poly",
                    points=np.column_stack([t[:, 0], oy + t[:, 1]]),
                    name="side_top_drawn",
                )
            )
    for s in spec.sections:
        if not s.profile:
            continue
        p = np.asarray(s.profile)
        h = float(np.ptp(p[:, 1]))
        oy -= h + 20.0
        lay = f"SECTION_{safe_layer(s.label)}"
        items.append(
            Item(
                lay,
                "poly",
                points=np.column_stack([p[:, 0], oy + p[:, 1]]),
                closed=True,
                name=f"section_{s.label}",
                user={"section": s.label, "orientation": s.orientation},
            )
        )
        items.append(
            Item(
                lay,
                "text",
                points=np.array([[0.0, oy + h + 4]]),
                text=f"SECTION {s.label}",
                height=4.0,
            )
        )
    # key values as annotations to the right of the plan
    xa = float(pts[:, 0].max()) + 15.0
    y = float(pts[:, 1].max())
    for line in annotation_lines(spec, res):
        items.append(Item("ANNOTATIONS", "text", points=np.array([[xa, y]]), text=line, height=3.0))
        y -= 5.5
    return items


def annotation_lines(spec: Spec, res: BuildResult) -> list[str]:
    m = spec.outline.measures
    p = res.params

    def fmt(sv, name):
        if sv.value is None:
            return f"{name}: missing"
        flag = "" if sv.status == Status.confirmed else " (est.)"
        return f"{name}: {sv.value:.1f} mm{flag}"

    return [
        f"sole2cad spec {spec.schema_version} - {spec.meta.project_name}",
        fmt(m.overall_length, "length"),
        fmt(m.ball_width, "ball width"),
        fmt(m.waist_width, "waist width"),
        fmt(m.heel_width, "heel width"),
        f"base {p.base_thickness:g} mm, lugs {p.lug_depth:g} mm, shank lugs {p.shank_lug_depth:g} mm",
        f"toe spring {res.rocker.toe_spring:.1f} mm, heel lift {res.rocker.heel_lift:.1f} mm",
        "NOT CONFIRMED - estimated values" if not spec.confirmed else "CONFIRMED",
    ]


def as_polyline(item: Item, samples: int = 400) -> np.ndarray:
    if item.kind == "nurbs":
        return eval_nurbs(item.nurbs, samples)[:, :2]
    return np.asarray(item.points)


_ = polygon_nurbs
