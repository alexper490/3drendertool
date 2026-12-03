"""Local OCR (Tesseract via pytesseract) on text-like clusters. Never calls the network.

Text candidates are grouped glyph-sized connected components of a colour mask. Each group is
cropped from the mask (text black on white), upscaled and read with Tesseract. Handwriting
will often fail; that is expected - callers keep the raw text and confidence and leave the
parsed value as status=missing when confidence is low.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import cv2
import numpy as np

from ..config import Config, find_tesseract


@dataclass
class TextGroup:
    bbox: tuple[int, int, int, int]  # x0, y0, x1, y1 page px
    n_glyphs: int
    color: str
    glyph_h: float


@dataclass
class OcrResult:
    group: TextGroup
    text: str
    confidence: float  # 0-100 (tesseract scale); -1 when OCR unavailable
    anchor: tuple[float, float] | None = None


_TESS: dict[str, object] = {}


def tesseract_ready(cfg: Config) -> bool:
    if "ok" in _TESS:
        return bool(_TESS["ok"])
    cmd = find_tesseract(cfg)
    ok = False
    if cmd:
        try:
            import pytesseract

            pytesseract.pytesseract.tesseract_cmd = cmd
            pytesseract.get_tesseract_version()
            ok = True
        except Exception:
            ok = False
    _TESS["ok"] = ok
    _TESS["cmd"] = cmd
    return ok


def glyph_groups(
    mask: np.ndarray, color: str, exclude: np.ndarray | None = None
) -> list[TextGroup]:
    H, W = mask.shape
    m = mask & ~exclude if exclude is not None else mask
    n, lab, stats, _ = cv2.connectedComponentsWithStats(m.astype(np.uint8), connectivity=8)
    hmin, hmax = 5, max(24, int(0.045 * min(H, W)))
    keep = np.zeros(n, bool)
    heights = []
    for i in range(1, n):
        x, y, w, h, a = stats[i]
        if a < 6 or h < hmin or h > hmax or w > 3 * hmax:
            continue
        if (w > 6 * h and h <= 3) or (h > 6 * w and w <= 3 and h > 0.7 * hmax):
            continue  # thin straight strokes: leaders, dashes
        if w >= 4.5 * h and w > 20:
            continue  # leader with an arrowhead: keep it out of the text so it can be followed
        keep[i] = True
        heights.append(h)
    if not heights:
        return []
    mh = float(np.median(heights))
    gm = keep[lab]
    k = cv2.getStructuringElement(
        cv2.MORPH_RECT, (max(3, int(1.1 * mh)) | 1, max(1, int(0.35 * mh)) | 1)
    )
    n2, lab2, stats2, _ = cv2.connectedComponentsWithStats(
        cv2.dilate(gm.astype(np.uint8), k), connectivity=8
    )
    groups: list[TextGroup] = []
    for j in range(1, n2):
        x, y, w, h, _ = stats2[j]
        members = np.unique(lab[(lab2 == j) & gm])
        members = members[members > 0]
        if len(members) == 0:
            continue
        xs0 = stats[members, cv2.CC_STAT_LEFT]
        ys0 = stats[members, cv2.CC_STAT_TOP]
        xs1 = xs0 + stats[members, cv2.CC_STAT_WIDTH]
        ys1 = ys0 + stats[members, cv2.CC_STAT_HEIGHT]
        bb = (int(xs0.min()), int(ys0.min()), int(xs1.max()), int(ys1.max()))
        bw, bh = bb[2] - bb[0], bb[3] - bb[1]
        if len(members) == 1 and (bw > 2.5 * bh or bh > 2.5 * bw):
            continue  # lone dash / tick, not a letter
        mw = stats[members, cv2.CC_STAT_WIDTH].astype(float)
        mhh = stats[members, cv2.CC_STAT_HEIGHT].astype(float)
        elongated = (mw > 2.2 * mhh) | (mhh > 2.2 * mw)
        if len(members) >= 2 and elongated.mean() >= 0.8:
            continue  # a dashed line, not a word
        groups.append(TextGroup(bb, len(members), color, mh))
    return _merge_stacked(groups, mh)


def _merge_stacked(groups: list[TextGroup], mh: float) -> list[TextGroup]:
    """Join text lines stacked directly above each other ("2mm base" / "thickness")."""
    groups = sorted(groups, key=lambda g: g.bbox[1])
    merged = True
    while merged:
        merged = False
        for i, a in enumerate(groups):
            for j in range(i + 1, len(groups)):
                b = groups[j]
                if a.n_glyphs < 2 or b.n_glyphs < 2:
                    continue
                gap = b.bbox[1] - a.bbox[3]
                ov = min(a.bbox[2], b.bbox[2]) - max(a.bbox[0], b.bbox[0])
                minw = min(a.bbox[2] - a.bbox[0], b.bbox[2] - b.bbox[0])
                if (
                    -0.3 * mh <= gap <= 0.9 * mh
                    and ov >= 0.3 * minw
                    and abs(a.bbox[0] - b.bbox[0]) <= 3 * mh
                ):
                    bb = (
                        min(a.bbox[0], b.bbox[0]),
                        a.bbox[1],
                        max(a.bbox[2], b.bbox[2]),
                        max(a.bbox[3], b.bbox[3]),
                    )
                    groups[i] = TextGroup(bb, a.n_glyphs + b.n_glyphs, a.color, a.glyph_h)
                    groups[i].lines = getattr(a, "lines", 1) + getattr(b, "lines", 1)  # type: ignore[attr-defined]
                    del groups[j]
                    merged = True
                    break
            if merged:
                break
    return groups


def _prep(mask_crop: np.ndarray, upscale: float) -> np.ndarray:
    img = np.where(mask_crop, 0, 255).astype(np.uint8)
    img = cv2.resize(img, None, fx=upscale, fy=upscale, interpolation=cv2.INTER_CUBIC)
    img = cv2.GaussianBlur(img, (3, 3), 0)
    return cv2.copyMakeBorder(img, 16, 16, 16, 16, cv2.BORDER_CONSTANT, value=255)


def read_group(mask: np.ndarray, g: TextGroup, cfg: Config) -> tuple[str, float]:
    if not tesseract_ready(cfg):
        return "", -1.0
    import pytesseract

    x0, y0, x1, y1 = g.bbox
    pad = 2
    crop = mask[max(0, y0 - pad) : y1 + pad, max(0, x0 - pad) : x1 + pad]
    up = cfg.ocr.upscale * (1.0 if g.glyph_h >= 14 else 14.0 / max(6.0, g.glyph_h))
    img = _prep(crop, up)
    psm = 10 if g.n_glyphs == 1 else (6 if getattr(g, "lines", 1) > 1 else 7)
    try:
        data = pytesseract.image_to_data(
            img,
            lang=cfg.ocr.languages,
            config=f"--psm {psm} --oem 1",
            output_type=pytesseract.Output.DICT,
            timeout=15,
        )
    except Exception:
        return "", 0.0
    words, confs = [], []
    for t, c in zip(data["text"], data["conf"], strict=False):
        t = (t or "").strip()
        try:
            c = float(c)
        except ValueError:
            c = -1.0
        if t and c >= 0:
            words.append(t)
            confs.append(c)
    text = re.sub(r"\s+", " ", " ".join(words)).strip()
    return text, float(np.mean(confs)) if confs else 0.0


def find_anchor(
    color_mask: np.ndarray, glyph_mask: np.ndarray, g: TextGroup
) -> tuple[float, float] | None:
    """Follow a leader line/arrow attached to a text group; return its far end (the anchor)."""
    x0, y0, x1, y1 = g.bbox
    reach = int(max(4, 0.9 * g.glyph_h))
    H, W = color_mask.shape
    bx0, by0, bx1, by1 = (
        max(0, x0 - reach),
        max(0, y0 - reach),
        min(W, x1 + reach),
        min(H, y1 + reach),
    )
    lines = color_mask & ~glyph_mask
    n, lab = cv2.connectedComponents(lines.astype(np.uint8), connectivity=8)
    if n <= 1:
        return None
    ids, counts = np.unique(lab[by0:by1, bx0:bx1], return_counts=True)
    best = [(c, i) for i, c in zip(ids, counts, strict=True) if i > 0]
    if not best:
        return None
    _, idx = max(best)
    ys, xs = np.nonzero(lab == idx)
    if len(xs) < max(8, g.glyph_h):  # too short to be a leader
        return None
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    k = int(np.argmax((xs - cx) ** 2 + (ys - cy) ** 2))
    tip = (float(xs[k]), float(ys[k]))
    # ignore "leaders" that end inside the text box (underlines, strike-throughs)
    if x0 - reach <= tip[0] <= x1 + reach and y0 - reach <= tip[1] <= y1 + reach:
        return None
    return tip


def ocr_masks(
    masks_by_color: dict[str, np.ndarray],
    excludes: dict[str, np.ndarray | None],
    cfg: Config,
    max_groups: int = 120,
) -> list[OcrResult]:
    results: list[OcrResult] = []
    for color, mask in masks_by_color.items():
        groups = glyph_groups(mask, color, excludes.get(color))
        groups = sorted(groups, key=lambda g: -g.n_glyphs)[:max_groups]
        if not groups:
            continue
        gm = np.zeros_like(mask)
        for g in groups:
            x0, y0, x1, y1 = g.bbox
            gm[y0:y1, x0:x1] |= mask[y0:y1, x0:x1]
        for g in groups:
            text, conf = read_group(mask, g, cfg)
            if conf >= 0:
                if not re.search(r"[A-Za-z0-9]", text):
                    continue
                if g.n_glyphs == 1 and not re.fullmatch(r"[A-Z]", text):
                    continue
            anchor = find_anchor(mask, gm, g) if color == "red" else None
            results.append(OcrResult(g, text, conf, anchor))
    return results
