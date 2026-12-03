"""DXF (ezdxf) and SVG exports of the shared layout."""

from __future__ import annotations

import html
from pathlib import Path

import ezdxf
import numpy as np

from .layout import Item, as_polyline

LAYER_COLORS = {  # AutoCAD color index
    "OUTLINE": 7,
    "TREAD_LUGS": 5,
    "TREAD_LUG_TOPS": 4,
    "TREAD_REGIONS": 8,
    "RECESSES": 6,
    "SECTION_LINES": 1,
    "SIDE_PROFILE": 3,
    "LOGO": 2,
    "ANNOTATIONS": 7,
}
SVG_COLORS = {
    "OUTLINE": "#000000",
    "TREAD_LUGS": "#1f6fe0",
    "TREAD_LUG_TOPS": "#7fb0ff",
    "TREAD_REGIONS": "#999999",
    "RECESSES": "#a000a0",
    "SECTION_LINES": "#d00000",
    "SIDE_PROFILE": "#009060",
    "LOGO": "#c8a000",
    "ANNOTATIONS": "#333333",
}


def _color(layer: str) -> int:
    if layer.startswith("SECTION_"):
        return 1
    if layer.startswith("MATERIAL_"):
        return 30
    return LAYER_COLORS.get(layer, 7)


def write_dxf(items: list[Item], path: Path) -> Path:
    doc = ezdxf.new("R2010", setup=True)
    doc.header["$INSUNITS"] = 4  # millimetres
    doc.header["$MEASUREMENT"] = 1  # metric
    doc.units = 4
    msp = doc.modelspace()
    # the standard layer set always exists (empty when e.g. a drawing has no lugs)
    standard = [
        "OUTLINE",
        "TREAD_LUGS",
        "RECESSES",
        "SECTION_LINES",
        "SIDE_PROFILE",
        "LOGO",
        "ANNOTATIONS",
    ]
    for layer in sorted(set(standard) | {it.layer for it in items}):
        doc.layers.add(layer, color=_color(layer))
    for it in items:
        attrs = {"layer": it.layer}
        if it.kind == "nurbs" and it.nurbs is not None:
            nb = it.nurbs
            msp.add_open_spline(
                control_points=[tuple(p) for p in nb.poles],
                degree=nb.degree,
                knots=list(nb.knots),
                dxfattribs=attrs,
            )
        elif it.kind == "poly":
            pts = [(float(x), float(y)) for x, y in np.asarray(it.points)[:, :2]]
            msp.add_lwpolyline(pts, close=it.closed, dxfattribs=attrs)
        elif it.kind == "text":
            x, y = np.asarray(it.points)[0][:2]
            t = msp.add_text(it.text, height=it.height, dxfattribs=attrs)
            t.set_placement((float(x), float(y)))
    doc.saveas(path)
    return path


def write_svg(items: list[Item], path: Path, margin: float = 10.0) -> Path:
    polys = [(it, as_polyline(it)) for it in items if it.kind != "text"]
    allp = np.vstack(
        [p for _, p in polys] + [np.asarray(it.points)[:, :2] for it in items if it.kind == "text"]
    )
    xmin, ymin = allp.min(axis=0) - margin
    xmax, ymax = allp.max(axis=0) + margin + [80.0, 0.0]
    w, h = xmax - xmin, ymax - ymin
    groups: dict[str, list[str]] = {}
    for it, p in polys:
        d = " ".join(f"{x:.3f},{-y:.3f}" for x, y in p)
        tag = "polygon" if it.closed else "polyline"
        col = SVG_COLORS.get(it.layer, "#d00000" if it.layer.startswith("SECTION_") else "#8a2be2")
        groups.setdefault(it.layer, []).append(
            f'<{tag} id="{html.escape(it.name)}" points="{d}" fill="none" stroke="{col}" stroke-width="0.3"/>'
        )
    for it in items:
        if it.kind == "text":
            x, y = np.asarray(it.points)[0][:2]
            groups.setdefault(it.layer, []).append(
                f'<text x="{x:.2f}" y="{-y:.2f}" font-size="{it.height:.1f}" font-family="sans-serif">{html.escape(it.text)}</text>'
            )
    body = "\n".join(
        f'<g id="{html.escape(k)}">\n' + "\n".join(v) + "\n</g>" for k, v in groups.items()
    )
    path.write_text(
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w:.1f}mm" height="{h:.1f}mm" '
        f'viewBox="{xmin:.2f} {-ymax:.2f} {w:.2f} {h:.2f}">\n<!-- sole2cad, mm; SVG y = -Y -->\n{body}\n</svg>\n',
        encoding="utf-8",
    )
    return path
