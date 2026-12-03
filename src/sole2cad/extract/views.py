"""Split a sheet into views (bottom / side / section / annotation) and classify them.

Raster pipeline:
1. geometry ink = black | dark | blue | yellow (red handled separately: annotations).
2. Long straight horizontal/vertical lines that *bridge* two big clusters (reference lines,
   baselines) are removed, one at a time, only if removing them splits a cluster.
3. Connected components of the dilated ink = view candidates; small ones = annotations.
4. Red clusters that do not overlap a geometry view become their own candidates (red-only
   section profiles); otherwise they are annotations of the view they overlap.
5. Heuristic classification (documented in docs/EXTRACTION.md) with scores kept for the report.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import cv2
import numpy as np
from scipy import ndimage as ndi

from ..config import Config
from ..spec.schema import ViewType
from .color import Masks


@dataclass
class ViewCandidate:
    id: str
    bbox: tuple[int, int, int, int]  # x0, y0, x1, y1 (exclusive)
    region: np.ndarray  # bool mask (crop of bbox) of pixels that belong to this view
    ink_px: int
    counts: dict[str, int] = field(default_factory=dict)
    type: ViewType = ViewType.unknown
    shaded: bool = False
    label: str | None = None
    scores: dict[str, float] = field(default_factory=dict)
    filled: np.ndarray | None = None  # bool crop: filled silhouette (largest component)
    long_axis_deg: float = 0.0  # orientation of the filled silhouette (image coords, deg)
    notes: list[str] = field(default_factory=list)

    @property
    def w(self) -> int:
        return self.bbox[2] - self.bbox[0]

    @property
    def h(self) -> int:
        return self.bbox[3] - self.bbox[1]

    def crop(self, a: np.ndarray) -> np.ndarray:
        x0, y0, x1, y1 = self.bbox
        return a[y0:y1, x0:x1]


def disk(r: int) -> np.ndarray:
    r = max(1, int(r))
    return cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1, 2 * r + 1))


def fill_holes(mask: np.ndarray) -> np.ndarray:
    return ndi.binary_fill_holes(mask)


def largest_component(mask: np.ndarray) -> np.ndarray:
    n, lab, stats, _ = cv2.connectedComponentsWithStats(mask.astype(np.uint8), connectivity=8)
    if n <= 1:
        return np.zeros_like(mask, dtype=bool)
    i = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
    return lab == i


def long_straight_lines(mask: np.ndarray, min_len: int, max_thick: int = 6) -> list[np.ndarray]:
    """Masks of long, *thin* horizontal / vertical straight strokes (morphological opening).

    Solid regions survive a long opening too, so components thicker than max_thick
    (perpendicular to the line) are rejected.
    """
    m = mask.astype(np.uint8)
    out = []
    for horiz, k in (
        (True, np.ones((1, min_len), np.uint8)),
        (False, np.ones((min_len, 1), np.uint8)),
    ):
        op = cv2.morphologyEx(m, cv2.MORPH_OPEN, k)
        n, lab, stats, _ = cv2.connectedComponentsWithStats(op)
        for i in range(1, n):
            w, h, area = (
                stats[i, cv2.CC_STAT_WIDTH],
                stats[i, cv2.CC_STAT_HEIGHT],
                stats[i, cv2.CC_STAT_AREA],
            )
            length = w if horiz else h
            if area / max(1, length) <= max_thick:
                out.append(lab == i)
    return out


def _pool_collinear(lines: list[np.ndarray], gap: int) -> list[np.ndarray]:
    """Merge straight pieces that lie on the same row/column with small gaps between them
    (a baseline cut by a crossing red line is still one baseline)."""
    info = []
    for m in lines:
        ys, xs = np.nonzero(m)
        horiz = (xs.max() - xs.min()) >= (ys.max() - ys.min())
        pos = float(ys.mean() if horiz else xs.mean())
        a0, a1 = (xs.min(), xs.max()) if horiz else (ys.min(), ys.max())
        info.append([horiz, pos, int(a0), int(a1), m])
    info.sort(key=lambda t: (t[0], round(t[1]), t[2]))
    out: list[list] = []
    for it in info:
        if out:
            last = out[-1]
            if last[0] == it[0] and abs(last[1] - it[1]) <= 3 and it[2] - last[3] <= gap:
                last[3] = max(last[3], it[3])
                last[4] = last[4] | it[4]
                continue
        out.append(list(it))
    return [t[4] for t in out]


def _has_free_end(line: np.ndarray, other: np.ndarray, r: int) -> bool:
    """True if, beyond at least one end of the line, there is no other ink nearby."""
    ys, xs = np.nonzero(line)
    horiz = (xs.max() - xs.min()) >= (ys.max() - ys.min())
    H, W = line.shape
    reach, half = 2 * r + 3, r + 1
    for end in (0, 1):
        if horiz:
            x = xs.max() if end else xs.min()
            yc = int(round(ys[xs == x].mean()))
            xa, xb = (x + 2, x + reach) if end else (x - reach, x - 2)
            box = other[
                max(0, yc - half) : min(H, yc + half + 1), max(0, xa) : max(0, min(W, xb + 1))
            ]
        else:
            y = ys.max() if end else ys.min()
            xc = int(round(xs[ys == y].mean()))
            ya, yb = (y + 2, y + reach) if end else (y - reach, y - 2)
            box = other[
                max(0, ya) : max(0, min(H, yb + 1)), max(0, xc - half) : min(W, xc + half + 1)
            ]
        if box.size == 0 or not box.any():
            return True
    return False


def remove_bridges(geo: np.ndarray, r: int, min_len: int, notes: list[str]) -> np.ndarray:
    """Remove long thin straight lines that connect two big clusters (reference lines,
    baselines). All candidates are removed at once (several lines often bridge the same two
    views); each one is put back if it touches at most one big cluster."""
    lines = _pool_collinear(long_straight_lines(geo, min_len), gap=3 * r)
    # Only lines that run partly through empty paper can be bridges; lines inside a view
    # (tread edges, render streaks) are surrounded by other ink along their whole length.
    # A reference line also has at least one FREE end sticking out into the paper, whereas a
    # straight stretch of an outline continues into the curve at both ends.
    band = disk(max(3, int(1.5 * r)))
    H, W = geo.shape
    cand = []
    for m in lines:
        ys, xs = np.nonzero(m)
        pad = 2 * r + 4
        y0, y1 = max(0, ys.min() - pad), min(H, ys.max() + pad + 1)
        x0, x1 = max(0, xs.min() - pad), min(W, xs.max() + pad + 1)
        md = cv2.dilate(m[y0:y1, x0:x1].astype(np.uint8), disk(2)) > 0
        other_ink = geo[y0:y1, x0:x1] & ~md
        other = cv2.dilate(other_ink.astype(np.uint8), band) > 0
        iso = float((~other[m[y0:y1, x0:x1]]).mean())
        if iso >= 0.08 and _has_free_end(m[y0:y1, x0:x1], other_ink, r):
            cand.append(m)
    lines = cand
    if not lines:
        return geo
    k = disk(r)
    dil_lines = [cv2.dilate(m.astype(np.uint8), disk(2)) > 0 for m in lines]
    all_lines = np.zeros_like(geo)
    for m in dil_lines:
        all_lines |= m
    cur = geo & ~all_lines
    n, lab, stats, _ = cv2.connectedComponentsWithStats(cv2.dilate(cur.astype(np.uint8), k))
    counts = np.bincount(lab[cur], minlength=n)
    counts[0] = 0
    bbox_area = (stats[:, cv2.CC_STAT_WIDTH] * stats[:, cv2.CC_STAT_HEIGHT]).astype(np.float64)
    bbox_area[0] = 0
    # "big" = view-sized. Removing a sparse view's own straight edges leaves fragments that
    # are small next to the main view; real bridges join two view-sized masses.
    big = set(
        np.nonzero(
            (counts >= 0.05 * max(1, counts.sum()))
            & ((counts >= 0.25 * counts.max()) | (bbox_area >= 0.25 * bbox_area.max()))
        )[0].tolist()
    )
    touch_k = disk(r + 2)
    for m, md in zip(lines, dil_lines, strict=True):
        touch = cv2.dilate(md.astype(np.uint8), touch_k) > 0
        touched = set(np.unique(lab[touch & (lab > 0)]).tolist()) & big
        if len(touched) >= 2:
            notes.append(f"removed bridging straight line ({int(m.sum())} px) between views")
        else:
            cur |= geo & md  # belongs to a single view (e.g. a ground reference line)
    return cur


def _fill_silhouette(ink: np.ndarray, radii: tuple[int, ...] = (2, 4, 7, 11)) -> np.ndarray:
    """Fill the outer silhouette of a linework cluster, closing progressively larger gaps
    until the filled area is a solid fraction of the ink's convex hull."""
    pts = cv2.findNonZero(ink.astype(np.uint8))
    hull_area = float(cv2.contourArea(cv2.convexHull(pts))) if pts is not None else 0.0
    best = np.zeros_like(ink, dtype=bool)
    for r in radii:
        p = r + 2
        m = (
            cv2.morphologyEx(np.pad(ink.astype(np.uint8), p), cv2.MORPH_CLOSE, disk(r))[p:-p, p:-p]
            > 0
        )
        filled = fill_holes(m)
        # drop thin attachments (reference lines, leaders) so they don't distort the shape
        opened = cv2.morphologyEx(filled.astype(np.uint8), cv2.MORPH_OPEN, disk(r + 2)) > 0
        filled = largest_component(opened if opened.any() else filled)
        if filled.sum() > best.sum():
            best = filled
        if hull_area and filled.sum() >= 0.6 * hull_area:
            break
    return best


def _shape_features(filled: np.ndarray) -> dict[str, float]:
    cnts, _ = cv2.findContours(filled.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not cnts:
        return {"area": 0.0, "solidity": 0.0, "aspect": 1.0, "angle": 0.0}
    c = max(cnts, key=cv2.contourArea)
    area = float(cv2.contourArea(c))
    hull = float(cv2.contourArea(cv2.convexHull(c))) or 1.0
    (_, _), (rw, rh), ang = cv2.minAreaRect(c)
    long_, short = max(rw, rh), max(1.0, min(rw, rh))
    angle = ang if rw >= rh else ang + 90.0
    return {"area": area, "solidity": area / hull, "aspect": long_ / short, "angle": float(angle)}


def segment_views(masks: Masks, cfg: Config) -> tuple[list[ViewCandidate], list[str]]:
    notes: list[str] = []
    H, W = masks.black.shape
    L = max(H, W)
    r = max(2, int(round(cfg.views.dilate_frac * L)))
    geo = masks.black | masks.dark | masks.blue | masks.yellow
    geo = remove_bridges(geo, r, max(20, int(cfg.views.bridge_line_frac * L)), notes)

    k = disk(r)
    n, lab = cv2.connectedComponents(cv2.dilate(geo.astype(np.uint8), k))
    cands: list[ViewCandidate] = []
    ink_counts = np.bincount(lab[geo], minlength=n)
    ink_counts[0] = 0
    # a view needs a minimum share of the page OR of the biggest cluster (faint sketches)
    min_ink = min(cfg.views.min_view_frac * H * W, 0.15 * float(ink_counts.max(initial=0)))
    for i in range(1, n):
        if ink_counts[i] == 0:
            continue
        comp = lab == i
        ink = geo & comp
        cnt = int(ink_counts[i])
        if cnt == 0:
            continue
        ys, xs = np.nonzero(ink)
        x0, y0, x1, y1 = int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1
        region = comp[y0:y1, x0:x1]
        counts = {
            name: int((masks.by_name(name)[y0:y1, x0:x1] & region).sum())
            for name in ("black", "dark", "blue", "yellow", "red")
        }
        v = ViewCandidate(f"v{len(cands)}", (x0, y0, x1, y1), region, cnt, counts)
        v.type = ViewType.annotation if cnt < min_ink else ViewType.unknown
        cands.append(v)

    # red-only clusters
    nr, labr = cv2.connectedComponents(cv2.dilate(masks.red.astype(np.uint8), k))
    geo_dil = lab > 0
    for i in range(1, nr):
        comp = labr == i
        red = masks.red & comp
        cnt = int(red.sum())
        if cnt == 0:
            continue
        overlap = int((comp & geo_dil).sum()) / max(1, int(comp.sum()))
        if overlap > 0.02:
            continue  # annotation of a geometry view
        ys, xs = np.nonzero(red)
        x0, y0, x1, y1 = int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1
        region = comp[y0:y1, x0:x1]
        v = ViewCandidate(f"v{len(cands)}", (x0, y0, x1, y1), region, cnt, {"red": cnt})
        v.type = ViewType.annotation  # promoted to section below if large
        v.notes.append("red-only cluster")
        cands.append(v)

    cands = _absorb_nested(cands, notes)
    classify_views(cands, masks, cfg)
    return cands, notes


def _absorb_nested(cands: list[ViewCandidate], notes: list[str]) -> list[ViewCandidate]:
    """A cluster whose bbox lies (>=90%) inside a bigger view's bbox is part of that view
    (e.g. a yellow logo or a detached lug inside the outline)."""
    order = sorted(cands, key=lambda v: -v.ink_px)
    kept: list[ViewCandidate] = []
    for v in order:
        host = None
        for k in kept:
            if k.type == ViewType.annotation or "red-only cluster" in k.notes:
                continue
            ix0, iy0 = max(v.bbox[0], k.bbox[0]), max(v.bbox[1], k.bbox[1])
            ix1, iy1 = min(v.bbox[2], k.bbox[2]), min(v.bbox[3], k.bbox[3])
            inter = max(0, ix1 - ix0) * max(0, iy1 - iy0)
            if inter >= 0.9 * v.w * v.h and k.ink_px >= v.ink_px:
                host = k
                break
        if host is None or "red-only cluster" in v.notes:
            kept.append(v)
            continue
        hx0, hy0, _, _ = host.bbox
        x0, y0, x1, y1 = v.bbox
        sub = host.region[y0 - hy0 : y1 - hy0, x0 - hx0 : x1 - hx0]
        sub |= v.region[: sub.shape[0], : sub.shape[1]]
        host.ink_px += v.ink_px
        for key, val in v.counts.items():
            host.counts[key] = host.counts.get(key, 0) + val
        if v.type != ViewType.annotation:
            notes.append(f"merged nested cluster {v.id} into {host.id}")
    for i, v in enumerate(kept):
        v.id = f"v{i}"
    return kept


def ensure_filled(v: ViewCandidate, masks: Masks) -> None:
    """Compute the filled silhouette for a view the user re-typed (annotations have none)."""
    if v.filled is not None:
        return
    geo = masks.black | masks.dark | masks.blue | masks.yellow | masks.red
    v.filled = _fill_silhouette(v.crop(geo) & v.region)
    f = _shape_features(v.filled)
    v.long_axis_deg = f["angle"]
    v.shaded = False


def classify_views(cands: list[ViewCandidate], masks: Masks, cfg: Config) -> None:
    geo_all = masks.black | masks.dark | masks.blue | masks.yellow
    big = [v for v in cands if v.type != ViewType.annotation]
    for v in big:
        ink = v.crop(geo_all) & v.region
        v.filled = _fill_silhouette(ink)
        f = _shape_features(v.filled)
        v.long_axis_deg = f["angle"]
        filled_area = max(1.0, f["area"])
        dark_in = float((v.crop(masks.dark) & v.filled).sum()) / filled_area
        v.shaded = dark_in > 0.45
        blue_frac = v.counts.get("blue", 0) / max(1, v.ink_px)
        asp = f["aspect"]
        aspect_score = float(np.exp(-(((asp - 2.7) / 0.6) ** 2)))
        bbox_area = max(1, v.w * v.h)
        fill_ratio = f["area"] / bbox_area
        v.scores = {
            "solidity": round(f["solidity"], 3),
            "aspect": round(asp, 2),
            "fill_ratio": round(fill_ratio, 3),
            "blue_frac": round(blue_frac, 3),
            "dark_frac": round(dark_in, 3),
        }
        v.scores["bottom"] = round(
            f["solidity"] ** 2
            * aspect_score
            * min(1.0, fill_ratio / 0.4)
            * (1 - min(1, 4 * blue_frac)),
            3,
        )
        if blue_frac > 0.05:
            v.type = ViewType.section
            v.notes.append("blue hatching -> section")

    geo_views = [v for v in big if v.type == ViewType.unknown]
    if any(v.shaded for v in geo_views):
        # Shaded renders: the outsole bottom is a solid dark mass; a side view usually carries
        # a light (unshaded) upper sketch, so weight by how dark the silhouette is.
        for v in geo_views:
            v.scores["bottom"] = round(v.scores["bottom"] * v.scores["dark_frac"] ** 2, 3)
    if geo_views:
        max_fill = max(float(v.filled.sum()) for v in geo_views)
        pool = [v for v in geo_views if float(v.filled.sum()) >= 0.3 * max_fill]
        bottom = max(pool, key=lambda v: v.scores["bottom"])
        if bottom.scores["bottom"] > 0.05:
            bottom.type = ViewType.bottom
        b_len = max(bottom.w, bottom.h)
        # side view: similar length, elongated, parallel to the bottom view
        side_pool = []
        for v in geo_views:
            if v is bottom:
                continue
            v_len = max(v.w, v.h)
            same_orient = (v.h >= v.w) == (bottom.h >= bottom.w)
            if 0.7 * b_len <= v_len <= 1.35 * b_len:
                side_pool.append((v.ink_px * (1.0 if same_orient else 0.6), v))
        if side_pool:
            side = max(side_pool, key=lambda t: t[0])[1]
            side.type = ViewType.side
        for v in geo_views:
            if v.type == ViewType.unknown:
                v.type = ViewType.detail
        ref_len = b_len
    else:
        ref_len = max((max(v.w, v.h) for v in big), default=0)

    # Section views: large clusters made mostly of red outline / blue hatching. They are often
    # small in *geometry* ink, so they arrive here as annotations.
    for v in cands:
        if v.type != ViewType.annotation or "red-only cluster" in v.notes or not ref_len:
            continue
        colored = v.counts.get("red", 0) + v.counts.get("blue", 0)
        if max(v.w, v.h) >= cfg.views.section_min_frac * ref_len and colored >= max(
            300, 0.25 * v.ink_px
        ):
            v.type = ViewType.section
            ink = v.crop(masks.red | masks.blue) & v.region
            v.filled = _fill_silhouette(ink)
            f = _shape_features(v.filled)
            v.long_axis_deg = f["angle"]
            v.scores = {"aspect": round(f["aspect"], 2), "solidity": round(f["solidity"], 3)}
            v.notes.append("large red/blue cluster -> section")

    # red-only clusters: large ones are section profiles drawn in red
    for v in cands:
        if v.type == ViewType.annotation and "red-only cluster" in v.notes and ref_len:
            if max(v.w, v.h) >= cfg.views.section_min_frac * ref_len and v.ink_px > 200:
                v.type = ViewType.section
                ink = v.crop(masks.red) & v.region
                v.filled = _fill_silhouette(ink)
                f = _shape_features(v.filled)
                v.long_axis_deg = f["angle"]
                v.scores = {"aspect": round(f["aspect"], 2), "solidity": round(f["solidity"], 3)}
                v.notes.append("large red-only cluster -> section profile")
