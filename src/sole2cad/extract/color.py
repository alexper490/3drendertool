"""Colour separation: linework (black/gray), red, blue, yellow masks via HSV, Otsu auto-tuned."""

from __future__ import annotations

from dataclasses import dataclass, field

import cv2
import numpy as np

from ..config import ColorConfig


@dataclass
class Masks:
    black: np.ndarray  # bool: geometry linework (low saturation, dark)
    red: np.ndarray
    blue: np.ndarray
    yellow: np.ndarray
    dark: np.ndarray  # bool: anything darker than the paper (for shaded renders)
    thresholds: dict = field(default_factory=dict)

    @property
    def ink(self) -> np.ndarray:
        return self.black | self.red | self.blue | self.yellow

    def by_name(self, name: str) -> np.ndarray:
        return getattr(self, name)

    def union(self, names: list[str]) -> np.ndarray:
        out = np.zeros_like(self.black)
        for n in names:
            out |= self.by_name(n)
        return out


def separate(rgb: np.ndarray, cfg: ColorConfig) -> Masks:
    hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
    h, s, v = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    red = (
        ((h <= cfg.red_h_low) | (h >= cfg.red_h_high)) & (s >= cfg.red_s_min) & (v >= cfg.red_v_min)
    )
    blue = (
        (h >= cfg.blue_h[0]) & (h <= cfg.blue_h[1]) & (s >= cfg.blue_s_min) & (v >= cfg.blue_v_min)
    )
    yellow = (
        (h >= cfg.yellow_h[0])
        & (h <= cfg.yellow_h[1])
        & (s >= cfg.yellow_s_min)
        & (v >= cfg.yellow_v_min)
    )
    red, blue, yellow = (_drop_specks(m, cfg.min_speck_px) for m in (red, blue, yellow))

    low_sat = s <= cfg.black_s_max
    if cfg.black_v_max is not None:
        vthr = int(cfg.black_v_max)
        method = "fixed"
    else:
        vals = v[low_sat]
        # Two estimates, take the more inclusive one:
        #  * Otsu over all low-saturation pixels (ink vs paper) - right for noisy scans/photos;
        #  * paper level minus a noise margin - right for clean digital linework, where faint
        #    pencil strokes (V 200-235) would otherwise be lost to Otsu's dark/light split.
        if vals.size > 100:
            otsu, _ = cv2.threshold(
                vals.reshape(-1, 1).astype(np.uint8), 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU
            )
            paper_lvl = int(np.percentile(vals, 75))
            near = vals[vals >= paper_lvl - 10].astype(np.float64)
            sigma = float(near.std()) if near.size else 0.0
            vthr = int(max(otsu, paper_lvl - max(20.0, 4.0 * sigma)))
        else:
            vthr = 128
        lo, hi = cfg.black_v_clamp
        vthr = int(np.clip(vthr, lo, hi))
        method = "auto(otsu|paper-margin)"
    black = low_sat & (v <= vthr)
    # Anti-aliased / JPEG fringes of coloured strokes look grayish; they must not count as
    # geometry (a red section line's fringe would otherwise bridge two views).
    colored = cv2.dilate((red | blue | yellow).astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
    black &= ~colored

    paper = int(np.percentile(v, 90))
    dark_thr = max(40, min(paper - 40, int(0.75 * paper)))
    dark = (v <= dark_thr) & ~colored

    return Masks(
        black=black,
        red=red,
        blue=blue,
        yellow=yellow,
        dark=dark,
        thresholds={
            "black_v_max": vthr,
            "black_method": method,
            "paper_v": paper,
            "dark_v_max": dark_thr,
        },
    )


def _drop_specks(mask: np.ndarray, min_px: int) -> np.ndarray:
    if min_px <= 1 or not mask.any():
        return mask
    n, lab, stats, _ = cv2.connectedComponentsWithStats(mask.astype(np.uint8), connectivity=8)
    keep = stats[:, cv2.CC_STAT_AREA] >= min_px
    keep[0] = False
    return keep[lab]


def debug_composite(m: Masks) -> np.ndarray:
    """RGB visualisation: black=gray, red=red, blue=blue, yellow=yellow on white."""
    out = np.full(m.black.shape + (3,), 255, np.uint8)
    out[m.black] = (60, 60, 60)
    out[m.blue] = (40, 80, 230)
    out[m.yellow] = (230, 190, 0)
    out[m.red] = (230, 30, 30)
    return out
