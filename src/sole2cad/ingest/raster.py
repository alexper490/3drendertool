"""Load raster inputs into normalised 8-bit sRGB pages. Originals are never modified.

Handles: multi-page TIFF, 1/8/16-bit and float samples, CMYK, palette, min-is-white,
associated/unassociated alpha, LZW/Deflate/JPEG compression (via tifffile+imagecodecs),
PNG/JPG with EXIF orientation and ICC profiles, HEIC (if pillow-heif is installed).
"""

from __future__ import annotations

import io
import math
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageCms, ImageOps


@dataclass
class RasterPage:
    rgb: np.ndarray  # H x W x 3 uint8, sRGB, white background
    index: int = 0
    dpi: tuple[float, float] | None = None
    source_mode: str = ""
    notes: list[str] = field(default_factory=list)
    deskew_deg: float = 0.0  # rotation applied (counter-clockwise, degrees)


# --------------------------------------------------------------------------- helpers


def _to_uint8(a: np.ndarray) -> np.ndarray:
    if a.dtype == np.uint8:
        return a
    if a.dtype == bool:
        return np.where(a, 255, 0).astype(np.uint8)
    if np.issubdtype(a.dtype, np.integer):
        maxv = np.iinfo(a.dtype).max
        # Many 16-bit files only use 12 bits; stretch to the used range when clearly so.
        amax = int(a.max()) if a.size else 0
        if 0 < amax < maxv // 8:
            maxv = amax
        return np.clip(a.astype(np.float64) * (255.0 / maxv), 0, 255).astype(np.uint8)
    a = a.astype(np.float64)
    if a.max() <= 1.0 + 1e-6:
        a = a * 255.0
    return np.clip(a, 0, 255).astype(np.uint8)


def _composite_white(rgb: np.ndarray, alpha: np.ndarray, associated: bool) -> np.ndarray:
    a = alpha.astype(np.float64)[..., None] / 255.0
    c = rgb.astype(np.float64)
    out = c + (1.0 - a) * 255.0 if associated else c * a + (1.0 - a) * 255.0
    return np.clip(out, 0, 255).astype(np.uint8)


def _cmyk_to_rgb(cmyk: np.ndarray) -> np.ndarray:
    c, m, y, k = (cmyk[..., i].astype(np.float64) / 255.0 for i in range(4))
    rgb = np.stack([(1 - c) * (1 - k), (1 - m) * (1 - k), (1 - y) * (1 - k)], axis=-1) * 255.0
    return np.clip(rgb, 0, 255).astype(np.uint8)


def _icc_to_srgb(img: Image.Image, notes: list[str]) -> Image.Image:
    icc = img.info.get("icc_profile")
    if not icc or img.mode not in ("RGB", "CMYK", "L"):
        return img
    try:
        src = ImageCms.ImageCmsProfile(io.BytesIO(icc))
        dst = ImageCms.createProfile("sRGB")
        out = ImageCms.profileToProfile(img, src, dst, outputMode="RGB")
        notes.append("converted embedded ICC profile to sRGB")
        return out
    except Exception as exc:  # broken profiles are common; fall back to plain conversion
        notes.append(f"ICC conversion failed ({exc.__class__.__name__}); used plain RGB")
        return img


# --------------------------------------------------------------------------- loaders


def _load_tiff(path: Path) -> list[RasterPage]:
    import tifffile

    pages: list[RasterPage] = []
    try:
        with tifffile.TiffFile(path) as tf:
            for i, page in enumerate(tf.pages):
                notes: list[str] = []
                arr = page.asarray()
                photometric = int(page.photometric)
                extras = list(page.extrasamples or ())
                spp = page.samplesperpixel
                mode = f"photometric={photometric} spp={spp} bps={page.bitspersample} dtype={arr.dtype}"
                if photometric == 3 and page.colormap is not None:  # palette
                    cmap = _to_uint8(np.asarray(page.colormap)).T  # N x 3
                    arr = cmap[arr]
                    notes.append("expanded palette")
                    alpha = None
                elif arr.ndim == 2:
                    bps = int(page.bitspersample)
                    if arr.dtype != bool and np.issubdtype(arr.dtype, np.integer) and bps < 8:
                        arr = (arr.astype(np.uint16) * (255 // (2**bps - 1))).astype(np.uint8)
                    g = _to_uint8(arr)
                    if photometric == 0:  # min-is-white
                        g = 255 - g
                        notes.append("inverted min-is-white")
                    arr, alpha = np.stack([g, g, g], axis=-1), None
                else:
                    arr8 = _to_uint8(arr)
                    if photometric == 5:  # separated (CMYK)
                        rgb = _cmyk_to_rgb(arr8[..., :4])
                        notes.append("converted CMYK to RGB (naive, no ICC)")
                        alpha = arr8[..., 4] if arr8.shape[-1] > 4 else None
                        arr = rgb
                    else:
                        alpha = arr8[..., 3] if arr8.shape[-1] >= 4 else None
                        if arr8.shape[-1] == 2:  # gray + alpha
                            alpha = arr8[..., 1]
                            arr = np.repeat(arr8[..., :1], 3, axis=-1)
                        else:
                            arr = arr8[..., :3]
                if alpha is not None:
                    associated = bool(extras) and int(extras[0]) == 1
                    if alpha.min() < 255:
                        arr = _composite_white(arr, alpha, associated)
                        notes.append(
                            f"composited {'associated' if associated else 'unassociated'} alpha on white"
                        )
                    else:
                        notes.append("alpha channel fully opaque; dropped")
                dpi = None
                xr = page.tags.get("XResolution")
                if xr is not None:
                    num, den = xr.value
                    if den:
                        dpi = (num / den, num / den)
                icc = page.tags.get("InterColorProfile")
                if icc is not None and photometric == 2:
                    im = Image.fromarray(np.ascontiguousarray(arr))
                    im.info["icc_profile"] = bytes(icc.value)
                    arr = np.asarray(_icc_to_srgb(im, notes).convert("RGB"))
                pages.append(RasterPage(np.ascontiguousarray(arr), i, dpi, mode, notes))
    except Exception as exc:  # fall back to Pillow for odd encodings
        pages = _load_pillow(path, note=f"tifffile failed ({exc.__class__.__name__}); used Pillow")
    return pages


def _load_pillow(path: Path, note: str | None = None) -> list[RasterPage]:
    if str(path).lower().endswith((".heic", ".heif")):
        try:
            import pillow_heif

            pillow_heif.register_heif_opener()
        except ImportError as exc:
            raise RuntimeError("HEIC input needs the 'heic' extra: uv sync --extra heic") from exc
    pages: list[RasterPage] = []
    with Image.open(path) as im:
        n = getattr(im, "n_frames", 1)
        for i in range(n):
            im.seek(i)
            notes = [note] if note else []
            frame = ImageOps.exif_transpose(im.copy())
            if frame is not im and im.getexif().get(274, 1) != 1:
                notes.append("applied EXIF orientation")
            mode = frame.mode
            dpi = frame.info.get("dpi")
            frame.info["icc_profile"] = im.info.get("icc_profile")
            if mode in ("I;16", "I;16B", "I;16L", "I", "F"):
                arr = _to_uint8(np.asarray(frame))
                arr = np.stack([arr] * 3, axis=-1)
            else:
                if mode == "P":
                    frame = frame.convert("RGBA")
                if frame.mode in ("RGBA", "LA"):
                    rgba = np.asarray(frame.convert("RGBA"))
                    rgb_img = (
                        _icc_to_srgb(Image.fromarray(rgba[..., :3]), notes)
                        if im.info.get("icc_profile")
                        else None
                    )
                    rgb = np.asarray(rgb_img) if rgb_img is not None else rgba[..., :3]
                    if rgba[..., 3].min() < 255:
                        arr = _composite_white(rgb, rgba[..., 3], associated=False)
                        notes.append("composited alpha on white")
                    else:
                        arr = rgb
                else:
                    frame = _icc_to_srgb(frame, notes)
                    arr = np.asarray(frame.convert("RGB"))
            pages.append(
                RasterPage(np.ascontiguousarray(arr), i, tuple(dpi) if dpi else None, mode, notes)
            )
    return pages


def load_raster(path: str | Path, kind: str) -> list[RasterPage]:
    path = Path(path)
    if kind == "tiff":
        return _load_tiff(path)
    return _load_pillow(path)


# --------------------------------------------------------------------------- deskew


def estimate_skew(rgb: np.ndarray, max_deg: float = 10.0) -> tuple[float, int]:
    """Median deviation (deg) of long near-axis-aligned lines from horizontal/vertical.

    Returns (angle, n_lines). Positive angle = content rotated counter-clockwise.
    """
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    edges = cv2.Canny(gray, 50, 150)
    min_len = int(0.15 * min(gray.shape))
    lines = cv2.HoughLinesP(
        edges, 1, np.pi / 720, threshold=80, minLineLength=min_len, maxLineGap=4
    )
    if lines is None:
        return 0.0, 0
    devs, weights = [], []
    for x1, y1, x2, y2 in np.asarray(lines).reshape(-1, 4):
        ang = math.degrees(math.atan2(-(y2 - y1), x2 - x1))  # y up
        dev = ((ang + 45) % 90) - 45  # deviation from nearest axis
        if abs(dev) <= max_deg:
            devs.append(dev)
            weights.append(math.hypot(x2 - x1, y2 - y1))
    if len(devs) < 3:
        return 0.0, len(devs)
    order = np.argsort(devs)
    cw = np.cumsum(np.asarray(weights)[order])
    median = float(np.asarray(devs)[order][np.searchsorted(cw, cw[-1] / 2)])
    return median, len(devs)


def rotate_white(rgb: np.ndarray, deg: float) -> np.ndarray:
    h, w = rgb.shape[:2]
    m = cv2.getRotationMatrix2D((w / 2, h / 2), -deg, 1.0)  # undo a CCW skew
    cos, sin = abs(m[0, 0]), abs(m[0, 1])
    nw, nh = int(h * sin + w * cos), int(h * cos + w * sin)
    m[0, 2] += nw / 2 - w / 2
    m[1, 2] += nh / 2 - h / 2
    return cv2.warpAffine(rgb, m, (nw, nh), flags=cv2.INTER_LINEAR, borderValue=(255, 255, 255))


def deskew(page: RasterPage, min_deg: float = 0.3, max_deg: float = 10.0) -> RasterPage:
    ang, n = estimate_skew(page.rgb, max_deg)
    if n >= 3 and min_deg <= abs(ang) <= max_deg:
        page.rgb = rotate_white(page.rgb, ang)
        page.deskew_deg = ang
        page.notes.append(f"deskewed by {ang:.2f} deg ({n} reference lines)")
    return page
