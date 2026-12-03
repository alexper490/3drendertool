"""Synthetic outsole drawing with known geometry (the ground truth for accuracy tests).

Layout follows the real samples: plan view upright (heel at the bottom, toe up), side view to
its right (ground on the left), red Section AA profile further right, red dashed A-A section
line, red callouts with leaders. Drawn 1:1 in a vector PDF; rasterised at any dpi.

Run directly to write the files for a visual check:
    python tests/fixtures/synth.py tests/fixtures/generated
"""

from __future__ import annotations

import math
import sys
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pymupdf
from scipy.interpolate import splev, splprep

MM = 72.0 / 25.4  # pt per mm
PAGE_W, PAGE_H = 240.0, 330.0  # mm
PLAN_HEEL = (75.0, 315.0)  # page mm of the heel back point; toe points up (-v)
SIDE_U = 150.0  # page u of the side view's ground line
SECTION_U = 205.0  # page u of the section profile's ground side

BLACK = (0, 0, 0)
RED = (0.85, 0.1, 0.1)
YELLOW = (0.95, 0.75, 0.05)


@dataclass
class Truth:
    length: float
    ball_width: float
    waist_width: float
    heel_width: float
    n_lugs: int
    base_thickness: float = 2.0
    lug_depth: float = 4.0
    toe_spring: float = 12.0
    heel_lift: float = 5.0
    outline: np.ndarray = field(default_factory=lambda: np.zeros((0, 2)))


def outline_mm(n: int = 720) -> np.ndarray:
    """Closed outline in the plan frame (X heel->toe, Y +lateral). Medial side has the arch."""
    ctrl = np.array(
        [
            (0, 0),
            (3, -18),
            (14, -32),
            (40, -38),
            (80, -31),
            (115, -30),
            (165, -42),
            (205, -52),
            (240, -52),
            (265, -42),
            (279, -22),
            (285, 0),
            (279, 22),
            (264, 40),
            (236, 49),
            (200, 47),
            (150, 42),
            (100, 40),
            (50, 40),
            (15, 31),
            (3, 17),
        ],
        dtype=float,
    )
    pts = np.vstack([ctrl, ctrl[:1]])
    tck, _ = splprep([pts[:, 0], pts[:, 1]], s=0, per=1, k=3)
    x, y = splev(np.linspace(0, 1, n, endpoint=False), tck)
    return np.column_stack([x, y])


def _widths(o: np.ndarray) -> tuple[float, float, float, float]:
    from sole2cad.extract.geom import width_profile

    L = float(o[:, 0].max() - o[:, 0].min())
    o = o - [o[:, 0].min(), 0]
    st = np.linspace(0.005 * L, 0.995 * L, 2000)
    wp = width_profile(o, st)
    w = wp[:, 1] - wp[:, 0]
    f = st / L
    ball = float(np.nanmax(w[(f >= 0.55) & (f <= 0.85)]))
    waist = float(np.nanmin(w[(f >= 0.30) & (f <= 0.60)]))
    heel = float(np.nanmax(w[(f >= 0.05) & (f <= 0.22)]))
    return L, ball, waist, heel


def _poly(center, kind: str, size: float, rot: float) -> np.ndarray:
    k = 3 if kind == "tri" else 4
    a0 = math.radians(rot)
    ang = a0 + np.arange(k) * 2 * math.pi / k
    r = size if kind == "tri" else size * math.sqrt(2)
    return np.column_stack([center[0] + r * np.cos(ang), center[1] + r * np.sin(ang)])


LUGS = [  # (X, Y, kind, connectors?)
    (45, -12, "tri", True),
    (45, 14, "quad", True),
    (90, -10, "quad", True),
    (90, 17, "tri", True),
    (150, -14, "tri", True),
    (150, 15, "quad", True),
    (195, -24, "quad", True),
    (195, 3, "tri", True),
    (195, 28, "quad", False),
    (240, -20, "tri", False),
    (240, 10, "quad", False),
    (264, -4, "tri", False),
]


def lugs_mm() -> list[tuple[np.ndarray, np.ndarray, bool]]:
    out = []
    for i, (x, y, kind, conn) in enumerate(LUGS):
        size = 8.0 if kind == "tri" else 6.0
        outer = _poly((x, y), kind, size, 15.0 * i)
        inner = (outer - [x, y]) * 0.45 + [x, y]
        out.append((outer, inner, conn))
    return out


def plan_to_page(p: np.ndarray) -> np.ndarray:
    """Plan (X, Y) mm -> page (u, v) mm; heel at PLAN_HEEL, toe up, +Y (lateral) to the right."""
    p = np.asarray(p, dtype=float)
    return np.column_stack([PLAN_HEEL[0] + p[:, 1], PLAN_HEEL[1] - p[:, 0]])


def side_curves(L: float, toe_spring: float, heel_lift: float) -> tuple[np.ndarray, np.ndarray]:
    x = np.linspace(0, L, 300)
    f = x / L
    zb = np.where(f > 0.7, toe_spring * ((f - 0.7) / 0.3) ** 2, 0.0)
    zb = zb + np.where(f < 0.1, heel_lift * ((0.1 - f) / 0.1) ** 2, 0.0)
    stack = 30 - 8 * f
    zt = zb + stack
    zt[-1] = zb[-1] + 3
    return np.column_stack([x, zb]), np.column_stack([x, zt])


def section_profile(L: float, base: float, lug: float) -> np.ndarray:
    """Closed outline (s, z): ground side z=0 with lugs of depth `lug`, base thickness `base`."""
    bottom = [(0.0, lug)]
    s = 6.0
    while s + 6 < L - 6:
        bottom += [(s, lug), (s, 0.0), (s + 6, 0.0), (s + 6, lug)]
        s += 12.0
    bottom += [(L, lug)]
    top = [(L, lug + base), (0.0, lug + base)]
    return np.array(bottom + top)


def _shape_poly(
    page: pymupdf.Page,
    pts_mm: np.ndarray,
    color,
    width_mm: float,
    closed=True,
    dashes=None,
    fill=None,
):
    sh = page.new_shape()
    pts = [pymupdf.Point(u * MM, v * MM) for u, v in pts_mm]
    if closed:
        pts = pts + [pts[0]]
    sh.draw_polyline(pts)
    sh.finish(color=color, width=width_mm * MM, closePath=closed, dashes=dashes, fill=fill)
    sh.commit()


def _text(page: pymupdf.Page, u: float, v: float, s: str, size_mm: float = 3.2, color=RED):
    page.insert_text(
        pymupdf.Point(u * MM, v * MM), s, fontsize=size_mm * MM, color=color, fontname="helv"
    )


def make_pdf(path: Path, duplicate_outline: bool = True) -> Truth:
    o = outline_mm()
    L, ball, waist, heel = _widths(o)
    doc = pymupdf.open()
    page = doc.new_page(width=PAGE_W * MM, height=PAGE_H * MM)
    lw = 0.35
    # plan outline (twice: the extractor must dedupe overlapping strokes)
    _shape_poly(page, plan_to_page(o), BLACK, lw)
    if duplicate_outline:
        _shape_poly(page, plan_to_page(o), BLACK, lw)
    # a channel band across the sole (touches the outline -> background, not a lug)
    for x in (118.0, 124.0):
        from sole2cad.extract.geom import width_profile

        wp = width_profile(o, np.array([x]))[0]
        _shape_poly(
            page,
            plan_to_page(np.array([[x, wp[0] + 0.2], [x, wp[1] - 0.2]])),
            BLACK,
            lw,
            closed=False,
        )
    # lugs
    for outer, inner, conn in lugs_mm():
        _shape_poly(page, plan_to_page(outer), BLACK, lw)
        _shape_poly(page, plan_to_page(inner), BLACK, lw)
        if conn:
            for a, b in zip(outer, inner, strict=True):
                _shape_poly(page, plan_to_page(np.array([a, b])), BLACK, lw, closed=False)
    # logo (yellow) between lug rows
    logo = np.array([[118 - 9, -14], [118 - 9, -4], [118 + 9, -4], [118 + 9, -14]]) + [-55, 0]
    _shape_poly(page, plan_to_page(logo), YELLOW, 0.3, fill=YELLOW)
    # red dashed longitudinal section line A-A with labels
    sec = plan_to_page(np.array([[-8.0, 2.0], [L + 8.0, 2.0]]))
    _shape_poly(page, sec, RED, 0.3, closed=False, dashes="[4 2] 0")
    _text(page, sec[0, 0] - 1.2, sec[0, 1] + 5.0, "A")
    _text(page, sec[1, 0] - 1.2, sec[1, 1] - 2.0, "A")
    # callout with leader into the base region
    tip = plan_to_page(np.array([[70.0, 33.0]]))[0]
    _shape_poly(page, np.array([[tip[0] + 14, tip[1]], tip]), RED, 0.25, closed=False)
    _text(page, tip[0] + 15, tip[1] + 1.2, "Exposed EVA", 2.6)
    # side view: vertical, heel at the bottom, ground on the left (u grows with Z)
    b, t = side_curves(L, 12.0, 5.0)
    side = np.vstack([b, t[::-1]])
    side_page = np.column_stack([SIDE_U + side[:, 1], PLAN_HEEL[1] - side[:, 0]])
    _shape_poly(page, side_page, BLACK, lw)
    # section AA profile (red), same scale, ground on the left
    prof = section_profile(L, 2.0, 4.0)
    prof_page = np.column_stack([SECTION_U + prof[:, 1], PLAN_HEEL[1] - prof[:, 0]])
    _shape_poly(page, prof_page, RED, 0.25)
    _text(page, SECTION_U - 4, PLAN_HEEL[1] + 9, "Section AA", 3.2)
    _text(page, SECTION_U + 9, PLAN_HEEL[1] - 150, "2mm base thickness", 2.6)
    _text(page, SECTION_U + 9, PLAN_HEEL[1] - 140, "4mm lug depth", 2.6)
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(path)
    return Truth(L, ball, waist, heel, len(LUGS), outline=o)


def rasterize(pdf: Path, out_png: Path, dpi: int) -> Path:
    with pymupdf.open(pdf) as doc:
        pix = doc[0].get_pixmap(matrix=pymupdf.Matrix(dpi / 72, dpi / 72), alpha=False)
        pix.save(out_png)
    return out_png


if __name__ == "__main__":
    outdir = Path(sys.argv[1] if len(sys.argv) > 1 else "tests/fixtures/generated")
    t = make_pdf(outdir / "synthetic_outsole.pdf")
    for d in (150, 300):
        rasterize(outdir / "synthetic_outsole.pdf", outdir / f"synthetic_outsole_{d}dpi.png", d)
    print(
        f"truth: L={t.length:.2f} ball={t.ball_width:.2f} waist={t.waist_width:.2f} heel={t.heel_width:.2f} lugs={t.n_lugs}"
    )
