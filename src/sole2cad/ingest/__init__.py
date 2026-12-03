"""Ingest: sniff the file, split PDF pages, render / normalise rasters, write previews.

Nothing here talks to the network. Confidential files are flagged so later stages (and any
future opt-in external feature) can refuse them.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np

from ..config import Config
from ..spec.schema import SourceFile
from .pdf import PdfPageInfo, classify_pdf, pdf_metadata, render_page
from .raster import RasterPage, deskew, load_raster
from .sniff import is_confidential, sha256, sniff


@dataclass
class IngestedPage:
    index: int
    rgb: np.ndarray  # normalised raster (rendered for PDFs)
    dpi: float | None  # render dpi for PDFs; file dpi for rasters (not a drawing scale!)
    page_class: str  # vector | raster | mixed | empty
    pdf_info: PdfPageInfo | None = None
    raster: RasterPage | None = None
    preview_path: Path | None = None
    notes: list[str] = field(default_factory=list)


@dataclass
class IngestResult:
    path: Path
    source: SourceFile
    pages: list[IngestedPage]
    metadata: dict = field(default_factory=dict)


def ingest(
    path: str | Path,
    cfg: Config,
    outdir: str | Path | None = None,
    *,
    pages: list[int] | None = None,
    do_deskew: bool = True,
) -> IngestResult:
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(path)
    kind = sniff(path)
    if kind == "unknown":
        raise ValueError(f"{path.name}: unsupported file type (not PDF/TIFF/PNG/JPG/HEIC)")
    meta = pdf_metadata(path) if kind == "pdf" else {}
    confidential = is_confidential(path, cfg.confidential_patterns, meta)
    out: list[IngestedPage] = []

    if kind == "pdf":
        infos = classify_pdf(path)
        for info in infos:
            if pages is not None and info.index not in pages:
                continue
            rgb, dpi_used = render_page(path, info.index, cfg.render_dpi)
            notes = []
            if dpi_used < cfg.render_dpi - 0.5:
                notes.append(
                    f"rendered at {dpi_used:.0f} dpi (capped from {cfg.render_dpi} for page size)"
                )
            out.append(
                IngestedPage(info.index, rgb, dpi_used, info.page_class, pdf_info=info, notes=notes)
            )
        n_pages = len(infos)
        page_classes = [i.page_class for i in infos]
    else:
        rpages = load_raster(path, kind)
        n_pages = len(rpages)
        for rp in rpages:
            if pages is not None and rp.index not in pages:
                continue
            if do_deskew:
                deskew(rp)
            dpi = rp.dpi[0] if rp.dpi else None
            out.append(
                IngestedPage(rp.index, rp.rgb, dpi, "raster", raster=rp, notes=list(rp.notes))
            )
        page_classes = ["raster"] * n_pages

    source = SourceFile(
        name=path.name,
        sha256=sha256(path),
        bytes=path.stat().st_size,
        kind=kind,
        pages=n_pages,
        confidential=confidential,
        page_classes=page_classes,
    )
    result = IngestResult(path, source, out, meta)
    if outdir is not None:
        write_previews(result, outdir)
    return result


def write_previews(result: IngestResult, outdir: str | Path) -> None:
    pages_dir = Path(outdir) / "pages"
    pages_dir.mkdir(parents=True, exist_ok=True)
    for p in result.pages:
        fp = pages_dir / f"page_{p.index:03d}.png"
        cv2.imwrite(str(fp), cv2.cvtColor(p.rgb, cv2.COLOR_RGB2BGR))
        p.preview_path = fp


__all__ = ["IngestResult", "IngestedPage", "ingest", "is_confidential", "sha256", "sniff"]
