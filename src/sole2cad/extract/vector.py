"""Vector extraction from PDF pages with real paths (PyMuPDF get_drawings / get_text).

Coordinates are PDF points (1/72 in), y down, as PyMuPDF reports them.
Views are located on the raster render first (shared with the raster pipeline); paths are then
assigned to the bottom view by bounding box.
"""

from __future__ import annotations

import colorsys
from dataclasses import dataclass, field

import numpy as np
import pymupdf

from ..config import Config
from .geom import (
    as_xy,
    chain_polylines,
    dedupe_polylines,
    detect_corners,
    point_in_poly,
    polyline_length,
    resample,
    signed_area,
)


@dataclass
class VPiece:
    pts: np.ndarray
    closed: bool
    color: str
    width: float
    dashed: bool


@dataclass
class VText:
    text: str
    bbox: tuple[float, float, float, float]
    color: str
    size: float


@dataclass
class VectorPlan:
    outline: np.ndarray  # pt, closed, resampled
    corners: list[int]
    lugs: list[dict]
    regions: list[dict]
    section_lines: list[np.ndarray]
    texts: list[VText]
    stats: dict = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    outline_source: str = "vector"  # vector | raster (render fallback; lugs/text still vector)


def color_class(rgb) -> str:
    if rgb is None:
        return "none"
    r, g, b = (float(c) for c in rgb[:3])
    h, s, v = colorsys.rgb_to_hsv(r, g, b)
    hd = h * 360
    if v >= 0.95 and s <= 0.08:
        return "white"
    if s < 0.25:
        return "black"
    if hd < 20 or hd >= 330:
        return "red"
    if 40 <= hd < 75:
        return "yellow"
    if 185 <= hd < 260:
        return "blue"
    return "other"


def _bezier(p0, p1, p2, p3, n: int) -> np.ndarray:
    t = np.linspace(0, 1, n)[:, None]
    return ((1 - t) ** 3) * p0 + 3 * ((1 - t) ** 2) * t * p1 + 3 * (1 - t) * t**2 * p2 + t**3 * p3


def page_pieces(page: pymupdf.Page) -> list[VPiece]:
    out: list[VPiece] = []
    for d in page.get_drawings():
        stroke = d.get("color")
        fill = d.get("fill")
        typ = d.get("type") or ""
        col = color_class(stroke if ("s" in typ and stroke is not None) else fill)
        dashes = str(d.get("dashes") or "")
        dashed = bool(dashes) and not dashes.startswith("[]") and dashes.strip() not in ("", "[] 0")
        width = float(d.get("width") or 0.0)
        cur: list[np.ndarray] = []

        def flush(closed=False, col=col, width=width, dashed=dashed):
            nonlocal cur
            if cur:
                pts = np.vstack(cur)
                keep = np.ones(len(pts), bool)
                keep[1:] = np.any(np.abs(np.diff(pts, axis=0)) > 1e-6, axis=1)
                pts = pts[keep]
                if len(pts) >= 2:
                    out.append(VPiece(pts, closed, col, width, dashed))
            cur = []

        for it in d.get("items", ()):
            kind = it[0]
            if kind == "re":
                flush()
                r = pymupdf.Rect(it[1])
                pts = np.array([[r.x0, r.y0], [r.x1, r.y0], [r.x1, r.y1], [r.x0, r.y1]])
                out.append(VPiece(pts, True, col, width, dashed))
                continue
            if kind == "qu":
                flush()
                q = it[1]
                pts = np.array(
                    [[q.ul.x, q.ul.y], [q.ur.x, q.ur.y], [q.lr.x, q.lr.y], [q.ll.x, q.ll.y]]
                )
                out.append(VPiece(pts, True, col, width, dashed))
                continue
            if kind == "l":
                seg = np.array([[it[1].x, it[1].y], [it[2].x, it[2].y]])
            elif kind == "c":
                p = [np.array([q.x, q.y]) for q in it[1:5]]
                chord = float(
                    np.linalg.norm(p[3] - p[0])
                    + np.linalg.norm(p[1] - p[0])
                    + np.linalg.norm(p[2] - p[3])
                )
                seg = _bezier(*p, n=int(np.clip(chord / 2, 4, 24)))
            else:
                continue
            if cur and np.abs(cur[-1][-1] - seg[0]).max() > 1e-3:
                flush()
            cur.append(seg if not cur else seg[1:])
        flush(bool(d.get("closePath")))
    return out


def page_texts(page: pymupdf.Page) -> list[VText]:
    out = []
    for block in page.get_text("dict").get("blocks", []):
        for line in block.get("lines", []):
            spans = [s for s in line.get("spans", []) if s.get("text", "").strip()]
            if not spans:
                continue
            text = " ".join(s["text"].strip() for s in spans)
            x0 = min(s["bbox"][0] for s in spans)
            y0 = min(s["bbox"][1] for s in spans)
            x1 = max(s["bbox"][2] for s in spans)
            y1 = max(s["bbox"][3] for s in spans)
            c = spans[0].get("color", 0)
            rgb = ((c >> 16) & 255) / 255, ((c >> 8) & 255) / 255, (c & 255) / 255
            out.append(
                VText(text, (x0, y0, x1, y1), color_class(rgb), float(spans[0].get("size", 0)))
            )
    return out


def extract_vector_plan(
    pdf_path,
    page_index: int,
    plan_bbox_pt,
    cfg: Config,
    fallback_outline_pt: np.ndarray | None = None,
) -> VectorPlan | None:
    """Outline, tread loops, dashed red section lines and text from the PDF paths.

    If the paths do not close into an outline loop (common in CAD exports: strokes split at
    every junction), the raster outline (converted to pt) is used as the outline and
    everything else still comes from the vector paths.
    """
    with pymupdf.open(pdf_path) as doc:
        page = doc[page_index]
        pieces = page_pieces(page)
        texts = page_texts(page)
        diag = float(np.hypot(page.rect.width, page.rect.height))
    stats = {"pieces": len(pieces)}
    x0, y0, x1, y1 = plan_bbox_pt
    mx, my = 0.05 * (x1 - x0), 0.05 * (y1 - y0)
    box = (x0 - mx, y0 - my, x1 + mx, y1 + my)

    def inside_box(p: np.ndarray) -> bool:
        return bool(
            p[:, 0].min() >= box[0]
            and p[:, 0].max() <= box[2]
            and p[:, 1].min() >= box[1]
            and p[:, 1].max() <= box[3]
        )

    geo = [p for p in pieces if p.color in ("black", "other", "none") and inside_box(p.pts)]
    stats["geometry_pieces_in_plan"] = len(geo)
    tol = max(0.2, 0.0005 * diag)
    closed = [(p.pts, True) for p in geo if p.closed]
    opens = [p.pts for p in geo if not p.closed]
    chained = chain_polylines(opens, tol)
    loops = [(pts, c) for pts, c in closed + chained if c and len(pts) >= 3]
    loops = dedupe_polylines(loops, tol)
    stats["closed_loops"] = len(loops)
    bbox_area = (x1 - x0) * (y1 - y0)
    areas = [abs(signed_area(p)) for p, _ in loops]
    cand = [(a, p) for a, (p, _) in zip(areas, loops, strict=True) if a >= 0.3 * bbox_area]
    source = "vector"
    if cand:
        o_area, outline = max(cand, key=lambda t: t[0])
    elif fallback_outline_pt is not None:
        outline = as_xy(fallback_outline_pt)
        o_area = abs(signed_area(outline))
        source = "raster"
    else:
        return None
    per = polyline_length(outline, closed=True)
    outline_r = resample(outline, int(np.clip(per / 1.0, 200, 1500)), closed=True)
    corners = detect_corners(
        outline_r, cfg.outline.corner_angle_deg, max(3, int(0.012 * len(outline_r)))
    )

    # inner loops: tread candidates
    a_min = cfg.tread.min_face_area_frac * o_area
    a_max = cfg.tread.max_lug_area_frac * o_area
    inner = []
    for a, (p, _) in zip(areas, loops, strict=True):
        if p is outline or not a_min <= a <= a_max:
            continue
        if point_in_poly(outline, p.mean(axis=0)) and all(
            point_in_poly(outline, q) for q in p[:: max(1, len(p) // 8)]
        ):
            inner.append({"pts": p, "area": a})
    inner.sort(key=lambda d: d["area"])
    for i, d in enumerate(inner):  # parent = smallest larger loop containing the centroid
        d["parent"] = None
        c = d["pts"].mean(axis=0)
        for e in inner[i + 1 :]:
            if e["area"] > d["area"] and point_in_poly(e["pts"], c):
                d["parent"] = id(e)
                break
    by_id = {id(d): d for d in inner}
    children: dict[int, list[dict]] = {}
    for d in inner:
        if d["parent"] is not None:
            children.setdefault(d["parent"], []).append(d)
    lugs, regions = [], []
    for d in inner:
        if d["parent"] is not None:
            continue
        kids = children.get(id(d), [])
        depth = 1
        k = kids
        while k:
            depth += 1
            k = [g for kk in k for g in children.get(id(kk), [])]
        if kids:
            top = max(kids, key=lambda e: e["area"])
            lugs.append(
                {
                    "outer": d["pts"],
                    "inner": top["pts"],
                    "conf": 0.8,
                    "kind": "lug",
                    "area": d["area"],
                    "nesting": depth,
                }
            )
        else:
            regions.append({"outer": d["pts"], "conf": 0.6, "kind": "region", "area": d["area"]})
    _ = by_id
    # section lines: dashed red paths, long
    L = float(max(np.ptp(outline_r[:, 0]), np.ptp(outline_r[:, 1])))
    red_dashed = [p.pts for p in pieces if p.color == "red" and p.dashed]
    sec_chains = chain_polylines(red_dashed, max(tol, 0.03 * L))
    section_lines = [pts for pts, _ in sec_chains if polyline_length(pts) >= 0.25 * L]
    stats.update(
        {
            "lugs": len(lugs),
            "regions": len(regions),
            "section_lines": len(section_lines),
            "texts": len(texts),
            "outline_source": source,
        }
    )
    return VectorPlan(
        as_xy(outline_r), corners, lugs, regions, section_lines, texts, stats, outline_source=source
    )
