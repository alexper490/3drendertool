"""PDF pages: classify vector / raster / mixed and render with PyMuPDF (no poppler)."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import numpy as np
import pymupdf

PageClass = Literal["vector", "raster", "mixed", "empty"]


@dataclass
class PdfPageInfo:
    index: int
    width_pt: float
    height_pt: float
    n_drawings: int
    n_images: int
    image_area_frac: float
    text_chars: int
    page_class: PageClass
    notes: list[str] = field(default_factory=list)


def classify_page(page: pymupdf.Page) -> PdfPageInfo:
    drawings = page.get_drawings()
    images = page.get_image_info()
    area = max(page.rect.width * page.rect.height, 1.0)
    img_area = sum((pymupdf.Rect(im["bbox"]) & page.rect).get_area() for im in images)
    frac = min(1.0, img_area / area)
    chars = len(page.get_text("text").strip())
    n = sum(len(d.get("items", ())) for d in drawings)  # drawing ops, not path objects
    if frac >= 0.5 and n < 200:
        cls: PageClass = "raster"
    elif frac <= 0.05 and n >= 20:
        cls = "vector"
    elif n < 20 and frac < 0.05:
        cls = "empty"
    else:
        cls = "mixed"
    return PdfPageInfo(
        page.number, page.rect.width, page.rect.height, n, len(images), frac, chars, cls
    )


def pdf_metadata(path: str | Path) -> dict:
    with pymupdf.open(path) as doc:
        return dict(doc.metadata or {})


def classify_pdf(path: str | Path) -> list[PdfPageInfo]:
    with pymupdf.open(path) as doc:
        return [classify_page(p) for p in doc]


def render_page(
    path: str | Path, index: int, dpi: int = 300, max_px: int = 9000
) -> tuple[np.ndarray, float]:
    """Render one page to RGB uint8. Returns (image, dpi_used); dpi is capped so the long
    side stays <= max_px (huge tech-pack sheets would otherwise need >100 MB per page)."""
    with pymupdf.open(path) as doc:
        page = doc[index]
        long_pt = max(page.rect.width, page.rect.height)
        dpi_used = float(min(dpi, max_px * 72.0 / long_pt))
        zoom = dpi_used / 72.0
        pix = page.get_pixmap(
            matrix=pymupdf.Matrix(zoom, zoom), alpha=False, colorspace=pymupdf.csRGB
        )
        img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
        return np.ascontiguousarray(img[..., :3]), dpi_used
