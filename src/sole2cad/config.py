"""Configuration: built-in defaults, optionally overridden by sole2cad.toml / sole2cad.local.toml.

Every threshold the extractors use lives here so it can be tuned without code changes and
reported in docs/EXTRACTION.md.
"""

from __future__ import annotations

import shutil
import tomllib
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field


class _Cfg(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ColorConfig(_Cfg):
    """HSV thresholds on OpenCV scales (H 0-179, S/V 0-255)."""

    # Saturation floors are low on purpose: pencil/marker colours in phone photos and JPEG
    # renders are pale (S 25-55). Hue is meaningless on near-black pixels, hence the V floors.
    red_h_low: int = 10  # red if H <= red_h_low ...
    red_h_high: int = 160  # ... or H >= red_h_high
    red_s_min: int = 25
    red_v_min: int = 60
    blue_h: tuple[int, int] = (95, 135)
    blue_s_min: int = 22
    blue_v_min: int = 60
    min_speck_px: int = 4  # coloured components smaller than this are JPEG chroma noise
    yellow_h: tuple[int, int] = (16, 38)
    yellow_s_min: int = 80
    yellow_v_min: int = 100
    black_s_max: int = 80  # linework is low-saturation...
    black_v_max: int | None = None  # ...and darker than this; None = Otsu auto-tune
    black_v_clamp: tuple[int, int] = (90, 238)  # keep the auto threshold inside this range
    # color semantics: which masks count as geometry vs annotation
    geometry_colors: list[str] = Field(default_factory=lambda: ["black"])
    annotation_colors: list[str] = Field(default_factory=lambda: ["red", "blue"])
    logo_colors: list[str] = Field(default_factory=lambda: ["yellow"])


class ViewConfig(_Cfg):
    dilate_frac: float = 0.006  # dilation radius as a fraction of the page's long side
    min_view_frac: float = 0.004  # ink pixels / page pixels below which a cluster is annotation
    bridge_line_frac: float = (
        0.06  # straight lines at least this long (frac of long side) may be bridges
    )
    section_min_frac: float = 0.25  # red cluster longer than this * bottom length -> section view


class OutlineConfig(_Cfg):
    close_radii_px: list[int] = Field(default_factory=lambda: [1, 2, 4, 7, 12])
    min_fill_frac: float = 0.25  # filled outline must cover this much of its view bbox
    smooth_sigma_frac: float = 0.002  # Gaussian smoothing of the contour (frac of perimeter)
    corner_angle_deg: float = 50.0  # turning angle above which a vertex is kept sharp
    n_points: int = 400


class TreadConfig(_Cfg):
    min_face_area_frac: float = 0.00004  # of outline area; smaller faces are stroke noise
    max_lug_area_frac: float = 0.06  # bigger closed regions are not lugs
    min_inradius_px: float = 1.2
    shape_match_max: float = 0.35  # cv2.matchShapes(top face, outer) for truncated pyramids
    min_solidity: float = 0.45


class OcrConfig(_Cfg):
    tesseract_cmd: str | None = None  # None = auto-detect
    upscale: float = 3.0
    min_confidence: float = 60.0  # below this a parsed value stays status=missing
    languages: str = "eng"


class SizeConfig(_Cfg):
    outsole_allowance_mm: float = 6.0  # outsole length = last length + this
    default_length_mm: float = 280.0  # last-resort assumed length (always flagged)


class Config(_Cfg):
    confidential_patterns: list[str] = Field(default_factory=lambda: ["*confidential*"])
    render_dpi: int = 300
    external_services_enabled: bool = False  # vision-LLM etc.: off by default (not built yet)
    colors: ColorConfig = Field(default_factory=ColorConfig)
    views: ViewConfig = Field(default_factory=ViewConfig)
    outline: OutlineConfig = Field(default_factory=OutlineConfig)
    tread: TreadConfig = Field(default_factory=TreadConfig)
    ocr: OcrConfig = Field(default_factory=OcrConfig)
    size: SizeConfig = Field(default_factory=SizeConfig)


def _deep_update(base: dict, upd: dict) -> dict:
    out = dict(base)
    for k, v in upd.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_update(out[k], v)
        else:
            out[k] = v
    return out


def load_config(path: str | Path | None = None, search_dir: str | Path | None = None) -> Config:
    """Defaults <- sole2cad.toml <- sole2cad.local.toml (in search_dir/cwd) <- explicit path."""
    data = Config().model_dump()
    root = Path(search_dir) if search_dir else Path.cwd()
    candidates = [root / "sole2cad.toml", root / "sole2cad.local.toml"]
    if path:
        candidates.append(Path(path))
    for c in candidates:
        if c.is_file():
            with c.open("rb") as fh:
                data = _deep_update(data, tomllib.load(fh))
    return Config.model_validate(data)


def find_tesseract(cfg: Config) -> str | None:
    if cfg.ocr.tesseract_cmd and Path(cfg.ocr.tesseract_cmd).is_file():
        return cfg.ocr.tesseract_cmd
    found = shutil.which("tesseract")
    if found:
        return found
    for p in (
        r"C:\Program Files\Tesseract-OCR\tesseract.exe",
        r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
    ):
        if Path(p).is_file():
            return p
    return None
