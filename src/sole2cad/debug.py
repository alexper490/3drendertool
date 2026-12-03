"""Debug / review artifacts: SVG overlays (referencing the page PNG), overlay.png, outline.svg."""

from __future__ import annotations

import html
from pathlib import Path

import cv2
import numpy as np

COLORS = {
    "outline": "#00a000",
    "lug": "#1f6fe0",
    "lug_inner": "#7fb0ff",
    "region": "#999999",
    "section_line": "#d000d0",
    "side": "#00a0c0",
    "side_top": "#80d0e0",
    "section": "#e02020",
    "logo": "#c8a000",
    "callout": "#ff7f00",
    "view": "#555555",
    "zone": "#8a2be2",
}


class SvgOverlay:
    def __init__(self, width: int, height: int, image_href: str | None = None):
        self.w, self.h = width, height
        self.parts: list[str] = []
        if image_href:
            self.parts.append(
                f'<image href="{html.escape(image_href)}" x="0" y="0" width="{width}" height="{height}" opacity="0.55"/>'
            )

    def poly(
        self,
        pts,
        color: str,
        width: float = 1.5,
        closed: bool = True,
        dash: str | None = None,
        fill: str = "none",
    ):
        pts = np.asarray(pts, dtype=float).reshape(-1, 2)
        if len(pts) < 2:
            return
        d = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
        tag = "polygon" if closed else "polyline"
        da = f' stroke-dasharray="{dash}"' if dash else ""
        self.parts.append(
            f'<{tag} points="{d}" fill="{fill}" stroke="{color}" stroke-width="{width}"{da}/>'
        )

    def rect(self, bbox, color: str, width: float = 1.0, label: str | None = None):
        x0, y0, x1, y1 = bbox
        self.parts.append(
            f'<rect x="{x0}" y="{y0}" width="{x1 - x0}" height="{y1 - y0}" fill="none" stroke="{color}" stroke-width="{width}"/>'
        )
        if label:
            self.text(x0 + 2, y0 - 3, label, color)

    def circle(self, x, y, r, color):
        self.parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{r}" fill="{color}"/>')

    def text(self, x, y, s, color="#000", size=11):
        self.parts.append(
            f'<text x="{x:.1f}" y="{y:.1f}" font-family="sans-serif" font-size="{size}" fill="{color}">{html.escape(s)}</text>'
        )

    def save(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        body = "\n".join(self.parts)
        path.write_text(
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {self.w} {self.h}" width="{self.w}" height="{self.h}">\n{body}\n</svg>\n',
            encoding="utf-8",
        )
        return path


def _bgr(hex_color: str) -> tuple[int, int, int]:
    h = hex_color.lstrip("#")
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    return (b, g, r)


class PngOverlay:
    def __init__(self, rgb: np.ndarray):
        self.img = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
        self.img = cv2.addWeighted(self.img, 0.6, np.full_like(self.img, 255), 0.4, 0)
        self.t = max(1, int(round(max(rgb.shape[:2]) / 900)))

    def poly(self, pts, color: str, closed: bool = True, width: int | None = None):
        p = np.asarray(pts, dtype=np.float64).reshape(-1, 1, 2).round().astype(np.int32)
        if len(p) >= 2:
            cv2.polylines(self.img, [p], closed, _bgr(color), width or self.t, cv2.LINE_AA)

    def rect(self, bbox, color: str, label: str | None = None):
        x0, y0, x1, y1 = (int(v) for v in bbox)
        cv2.rectangle(self.img, (x0, y0), (x1, y1), _bgr(color), self.t)
        if label:
            self.text(x0 + 2, max(12, y0 - 4), label, color)

    def dot(self, x, y, color: str, r: int | None = None):
        cv2.circle(self.img, (int(x), int(y)), r or 2 * self.t + 1, _bgr(color), -1, cv2.LINE_AA)

    def text(self, x, y, s, color: str):
        cv2.putText(
            self.img,
            s,
            (int(x), int(y)),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.35 * self.t + 0.1,
            _bgr(color),
            self.t,
            cv2.LINE_AA,
        )

    def save(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(path), self.img)
        return path


def outline_svg_mm(
    path: Path,
    outline_mm,
    lugs_mm=(),
    inners_mm=(),
    regions_mm=(),
    section_paths_mm=(),
    logos_mm=(),
) -> Path:
    """Plan-view curves in mm (CAD-ready preview). SVG y is flipped so +Y (lateral) points up."""
    pts = np.asarray(outline_mm, dtype=float)
    xmin, ymin = pts.min(axis=0) - 10
    xmax, ymax = pts.max(axis=0) + 10
    w, h = xmax - xmin, ymax - ymin

    def fmt(p):
        p = np.asarray(p, dtype=float).reshape(-1, 2)
        return " ".join(f"{x:.3f},{-y:.3f}" for x, y in p)

    parts = [
        f'<polygon id="outline" points="{fmt(pts)}" fill="none" stroke="#000" stroke-width="0.4"/>'
    ]
    for i, p in enumerate(lugs_mm):
        parts.append(
            f'<polygon id="lug{i}" points="{fmt(p)}" fill="none" stroke="#1f6fe0" stroke-width="0.25"/>'
        )
    for i, p in enumerate(inners_mm):
        if p is not None:
            parts.append(
                f'<polygon id="lug{i}_top" points="{fmt(p)}" fill="none" stroke="#7fb0ff" stroke-width="0.2"/>'
            )
    for i, p in enumerate(regions_mm):
        parts.append(
            f'<polygon id="region{i}" points="{fmt(p)}" fill="none" stroke="#999" stroke-width="0.2"/>'
        )
    for i, p in enumerate(section_paths_mm):
        parts.append(
            f'<polyline id="section{i}" points="{fmt(p)}" fill="none" stroke="#d000d0" stroke-width="0.3" stroke-dasharray="3,2"/>'
        )
    for i, p in enumerate(logos_mm):
        parts.append(
            f'<polygon id="logo{i}" points="{fmt(p)}" fill="none" stroke="#c8a000" stroke-width="0.25"/>'
        )
    body = "\n".join(parts)
    path.write_text(
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w:.2f}mm" height="{h:.2f}mm" '
        f'viewBox="{xmin:.3f} {-ymax:.3f} {w:.3f} {h:.3f}">\n'
        f"<!-- sole2cad plan view, units mm. X heel->toe, SVG y = -Y (lateral up). -->\n{body}\n</svg>\n",
        encoding="utf-8",
    )
    return path
