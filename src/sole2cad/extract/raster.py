"""Raster extraction: plan outline + frame, tread regions, side profile, section lines and
section profiles, logos. Everything here works in page pixels; the pipeline converts to mm.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import cv2
import numpy as np
from scipy import ndimage as ndi
from scipy.ndimage import median_filter
from skimage.morphology import skeletonize

from ..config import Config
from .color import Masks
from .geom import (
    Frame2D,
    as_xy,
    ensure_ccw,
    fit_closed_curve,
    point_in_poly,
    polygon_principal_axis,
    polyline_length,
    resample,
    simplify,
    width_profile,
)
from .views import (
    ViewCandidate,
    _has_free_end,
    disk,
    fill_holes,
    largest_component,
    long_straight_lines,
)

# --------------------------------------------------------------------------- helpers


def stroke_width(ink: np.ndarray) -> float:
    if ink.sum() < 20:
        return 2.0
    dt = cv2.distanceTransform(ink.astype(np.uint8), cv2.DIST_L2, 3)
    sk = skeletonize(ink)
    vals = dt[sk]
    return float(max(1.0, 2.0 * np.median(vals))) if vals.size else 2.0


def _close_padded(mask: np.ndarray, r: int) -> np.ndarray:
    """Morphological closing that does not grow shapes near the array edge (OpenCV's erosion
    treats outside pixels as foreground, so the mask is padded first)."""
    p = r + 2
    m = np.pad(mask.astype(np.uint8), p)
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, disk(r))
    return m[p:-p, p:-p] > 0


def _contour_of(mask: np.ndarray, offset: tuple[int, int]) -> np.ndarray | None:
    cnts, _ = cv2.findContours(mask.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    if not cnts:
        return None
    c = max(cnts, key=cv2.contourArea)
    return as_xy(c) + np.array(offset, dtype=np.float64)


def _crop(view: ViewCandidate, a: np.ndarray, pad: int = 0) -> np.ndarray:
    x0, y0, x1, y1 = view.bbox
    sub = a[y0:y1, x0:x1] & view.region
    return np.pad(sub, pad) if pad else sub


def _grown_box(view: ViewCandidate, shape, grow: int) -> tuple[int, int, int, int]:
    H, W = shape[:2]
    x0, y0, x1, y1 = view.bbox
    return max(0, x0 - grow), max(0, y0 - grow), min(W, x1 + grow), min(H, y1 + grow)


def _crop_grown(
    view: ViewCandidate, a: np.ndarray, pad: int, grow: int
) -> tuple[np.ndarray, tuple[int, int]]:
    """Crop with the view's box and region grown by `grow` px. Segmentation may have erased
    drawing pixels that coincide with a removed reference line (a heel resting on a baseline),
    which shrinks the view's box/region; growing restores them. Returns (crop, page origin)."""
    X0, Y0, X1, Y1 = _grown_box(view, a.shape, grow)
    x0, y0, x1, y1 = view.bbox
    reg = np.zeros((Y1 - Y0, X1 - X0), np.uint8)
    reg[y0 - Y0 : y1 - Y0, x0 - X0 : x1 - X0] = view.region
    reg = cv2.dilate(reg, disk(grow)) > 0
    return np.pad(a[Y0:Y1, X0:X1] & reg, pad), (X0 - pad, Y0 - pad)


def oscillations(e: np.ndarray, rel_amp: float = 0.004) -> float:
    """Roughness of an edge profile: total variation of its high-pass part, per station.

    Lugs (teeth) make a lot of short up-and-down travel; a smooth upper / midsole edge makes
    little even when it bends a lot. Small jitter below rel_amp*len is ignored.
    """
    if len(e) < 10:
        return 0.0
    w = max(5, int(0.08 * len(e))) | 1
    res = e - median_filter(e, size=w, mode="nearest")
    thr = max(1.0, rel_amp * len(e))
    res = np.where(np.abs(res) < thr, 0.0, res)
    return float(np.abs(np.diff(res)).sum() / len(e))


def contact_fraction(e: np.ndarray, sign: float, tol: float) -> float:
    """Largest fraction of stations lying on one outer supporting (hull) line of the edge.
    sign=-1 when the outer side is the smaller coordinate."""
    n = len(e)
    if n < 10:
        return 0.0
    s = np.arange(n, dtype=np.float64)
    v = sign * e
    hull = cv2.convexHull(np.column_stack([s, v]).astype(np.float32)).reshape(-1, 2)
    best = 0
    for i in range(len(hull)):
        p, q = hull[i], hull[(i + 1) % len(hull)]
        if abs(q[0] - p[0]) < 2:
            continue
        m = (q[1] - p[1]) / (q[0] - p[0])
        b = p[1] - m * p[0]
        if not np.all(v <= m * s + b + 0.5):
            continue  # not an outer edge
        a0, a1 = sorted((int(p[0]), int(q[0])))
        seg = slice(a0, a1 + 1)
        best = max(best, int(np.sum(np.abs(v[seg] - (m * s[seg] + b)) <= tol)))
    return best / n


def _interp_nan(a: np.ndarray) -> np.ndarray:
    a = a.astype(np.float64).copy()
    ok = ~np.isnan(a)
    if ok.sum() < 2:
        return a
    idx = np.arange(len(a))
    a[~ok] = np.interp(idx[~ok], idx[ok], a[ok])
    return a


def _edge_profiles(mask: np.ndarray, vertical: bool) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Per station along the long axis: min and max coordinate of mask pixels, and count."""
    m = mask if not vertical else mask.T  # stations along axis 1 after transpose? keep explicit
    # stations = columns of m
    has = m.any(axis=0)
    n = m.shape[1]
    lo = np.full(n, np.nan)
    hi = np.full(n, np.nan)
    cnt = m.sum(axis=0).astype(np.float64)
    rows = np.arange(m.shape[0])[:, None]
    big = np.where(m, rows, m.shape[0] + 1)
    lo[has] = big.min(axis=0)[has]
    small = np.where(m, rows, -1)
    hi[has] = small.max(axis=0)[has]
    return lo, hi, cnt


# --------------------------------------------------------------------------- plan view


@dataclass
class PlanGeometry:
    view: ViewCandidate
    contour_px: np.ndarray  # page px, fitted closed curve
    corners: list[int]
    frame: Frame2D  # page px -> plan frame in px units (X heel->toe, Y +lateral)
    length_px: float
    max_width_px: float
    stroke_px: float
    filled: np.ndarray  # bool crop (view bbox + pad) of the filled outline (outer edge)
    pad: int
    mode: str  # linework | shaded
    heel_confidence: float
    lateral_confidence: float
    notes: list[str] = field(default_factory=list)
    origin: tuple[int, int] = (0, 0)  # page px of filled[0, 0]
    grow: int = 0

    @property
    def offset(self) -> tuple[int, int]:
        return self.origin


def extract_plan(view: ViewCandidate, masks: Masks, cfg: Config) -> PlanGeometry | None:
    pad = 16  # > largest closing radius, so closings never touch the array edge
    notes: list[str] = []
    mode = "shaded" if view.shaded else "linework"
    # red strokes crossing the outline were cut out of the black mask (5x5 around red);
    # add them back slightly fatter so the outline stays closed where a section line crosses
    # Only red pixels next to black ink are added (patching the crossing); leaders, arrowheads and
    # labels standing off the outline must not become outline spurs.
    red_d = cv2.dilate(masks.red.astype(np.uint8), disk(3)) > 0
    near_black = cv2.dilate(masks.black.astype(np.uint8), disk(4)) > 0
    base = masks.black | masks.yellow | (red_d & near_black)
    if mode == "shaded":
        base = base | masks.dark
    grow = max(8, int(0.02 * max(view.w, view.h)))
    ink, origin = _crop_grown(view, base, pad, grow)
    sw = stroke_width(_crop_grown(view, masks.black, pad, grow)[0]) if mode == "linework" else 2.0
    # Reference lines (baselines, length guides) are not outline: a long straight stroke with a
    # free end is removed before closing, so closing cannot fill wedges against it.
    long_side = max(view.w, view.h)
    r_ref = max(3, int(0.006 * long_side))
    removed = np.zeros_like(ink)
    for ln in long_straight_lines(ink, max(20, int(0.2 * long_side))):
        ln_d = cv2.dilate(ln.astype(np.uint8), disk(2)) > 0
        if _has_free_end(ln, ink & ~ln_d, r_ref):
            removed |= ink & ln_d
            ink &= ~ln_d
            notes.append(
                f"ignored a straight reference line ({int(ln.sum())} px) touching the outline"
            )
    if removed.any():
        # Where the outline is tangent to the reference line (heel on a baseline) the two share
        # pixels; give back the line pixels inside the drawing's convex hull so the outline
        # stays closed there. The parts sticking out into the paper stay removed.
        hull_pts = cv2.findNonZero(ink.astype(np.uint8))
        if hull_pts is not None:
            hull = np.zeros(ink.shape, np.uint8)
            cv2.fillConvexPoly(hull, cv2.convexHull(hull_pts), 1)
            ink |= removed & (cv2.dilate(hull, disk(3)) > 0)
    bbox_area = view.w * view.h
    tries = []
    for r in cfg.outline.close_radii_px:
        m = cv2.morphologyEx(ink.astype(np.uint8), cv2.MORPH_CLOSE, disk(r)) > 0
        f = fill_holes(m)
        # opening removes thin attachments (leaders); tied to the stroke width, NOT to r: a large
        # opening erodes narrow strips of sole between the outline and the first tread band
        r_open = max(2, int(round(sw)) + 1) if mode == "linework" else 5
        f = largest_component(
            cv2.morphologyEx(f.astype(np.uint8), cv2.MORPH_OPEN, disk(r_open)) > 0
        )
        if f.sum() == 0:
            continue
        cnt = _contour_of(f, (0, 0))
        hull = cv2.contourArea(cv2.convexHull(cnt.astype(np.float32))) or 1.0
        solidity = float(f.sum()) / hull
        ok = f.sum() >= cfg.outline.min_fill_frac * bbox_area and solidity >= 0.8
        tries.append((r, f, solidity, ok))
    # Smallest acceptable radius whose area reaches 99% of the area at the reference radius
    # (largest acceptable radius <= 7 px). A smaller radius that falls short still has a gap
    # in a faint/sketchy outline through which the fill leaked (missing heel, bays).
    good = [t for t in tries if t[3]]
    if not good:
        return None
    ref_pool = [t for t in good if t[0] <= 7] or good
    ref_area = float(ref_pool[-1][1].sum())
    r, filled, solidity, _ = next(t for t in good if float(t[1].sum()) >= 0.99 * ref_area)
    # Seal small leaks: a narrow gap lets the fill run into one tread face, leaving a bay.
    # Closing the *filled* shape seals entrances narrower than 2*rc, the bay becomes a hole
    # and is filled; wide real concavities (the arch) are untouched.
    rc = max(3, int(0.008 * max(view.w, view.h)))
    sealed = largest_component(fill_holes(_close_padded(filled, rc)))
    if sealed.sum() > filled.sum() * 1.002:
        notes.append(f"sealed a leak into the tread ({int(sealed.sum() - filled.sum())} px)")
    filled = sealed
    notes.append(
        f"outline closed with radius {r}px (solidity {solidity:.2f}, stroke {sw:.1f}px, mode {mode})"
    )
    outer = filled
    if mode == "linework" and sw >= 2.0:
        center = (
            cv2.erode(filled.astype(np.uint8), disk(max(1, int(round(sw / 2)))), iterations=1) > 0
        )
        if center.sum() > 0.8 * filled.sum():
            filled = center
            notes.append("contour moved to stroke centreline")
    raw = _contour_of(filled, origin)
    if raw is None or len(raw) < 20:
        return None
    fitted, corners = fit_closed_curve(
        raw, cfg.outline.n_points, cfg.outline.corner_angle_deg, cfg.outline.smooth_sigma_frac
    )
    frame, length_px, max_w, heel_conf, lat_conf, fnotes = plan_frame(fitted)
    notes += fnotes
    return PlanGeometry(
        view,
        fitted,
        corners,
        frame,
        length_px,
        max_w,
        sw,
        outer,
        pad,
        mode,
        heel_conf,
        lat_conf,
        notes,
        origin,
        grow,
    )


def plan_frame(poly: np.ndarray) -> tuple[Frame2D, float, float, float, float, list[str]]:
    """Heel->toe axis, heel back point at X=0, +Y lateral (medial = side with the arch dip)."""
    notes = []
    c, a = polygon_principal_axis(poly)
    an = np.array([-a[1], a[0]])
    tn = np.column_stack([(poly - c) @ a, (poly - c) @ an])
    tmin, tmax = tn[:, 0].min(), tn[:, 0].max()
    L = tmax - tmin
    st = np.linspace(tmin + 0.005 * L, tmax - 0.005 * L, 300)
    wp = width_profile(tn, st)
    w = wp[:, 1] - wp[:, 0]
    f = (st - tmin) / L
    w_lo, w_hi = np.nanmax(w[f < 0.35]), np.nanmax(w[f > 0.65])
    heel_conf = float(np.clip(abs(w_hi - w_lo) / max(w_lo, w_hi) / 0.15, 0, 1)) * 0.8 + 0.1
    if w_hi < w_lo:  # narrow end is the heel; make +t point heel -> toe
        a, an = -a, -an
        tn = np.column_stack([(poly - c) @ a, (poly - c) @ an])
        st = np.linspace(tn[:, 0].min() + 0.005 * L, tn[:, 0].max() - 0.005 * L, 300)
        wp = width_profile(tn, st)
        f = (st - tn[:, 0].min()) / L
    notes.append(f"heel = narrower end (confidence {heel_conf:.2f})")

    def dip(e: np.ndarray) -> float:
        e = _interp_nan(e)
        i1, i2 = np.searchsorted(f, 0.2), min(len(f) - 1, np.searchsorted(f, 0.75))
        chord = np.interp(f, [f[i1], f[i2]], [e[i1], e[i2]])
        sel = (f >= 0.3) & (f <= 0.6)
        return float(np.nanmax(chord[sel] - e[sel]))

    d_plus, d_minus = dip(wp[:, 1]), dip(-wp[:, 0])
    lat_conf = float(np.clip(abs(d_plus - d_minus) / (0.02 * L), 0, 1)) * 0.8 + 0.1
    if d_plus > d_minus:  # +n side has the arch -> medial; lateral is -n
        an = -an
    notes.append(f"medial = side with deeper arch dip (confidence {lat_conf:.2f})")
    tn = np.column_stack([(poly - c) @ a, (poly - c) @ an])
    frame = Frame2D(origin=c, ax=a, an=an, t0=float(tn[:, 0].min()), n0=0.0)
    return frame, float(L), float(np.nanmax(wp[:, 1] - wp[:, 0])), heel_conf, lat_conf, notes


def outline_measures(points_mm: np.ndarray) -> dict[str, tuple[float, float]]:
    """Length + ball/waist/heel widths and their X stations (plan frame, mm)."""
    L = float(points_mm[:, 0].max())
    st = np.linspace(0.005 * L, 0.995 * L, 400)
    wp = width_profile(points_mm, st)
    w = wp[:, 1] - wp[:, 0]
    f = st / L

    def arg(sel, fn):
        idx = np.nonzero(sel & ~np.isnan(w))[0]
        i = idx[fn(w[idx])]
        return float(w[i]), float(st[i])

    return {
        "length": (L, 0.0),
        "ball": arg((f >= 0.55) & (f <= 0.85), np.argmax),
        "waist": arg((f >= 0.30) & (f <= 0.60), np.argmin),
        "heel": arg((f >= 0.05) & (f <= 0.22), np.argmax),
    }


# --------------------------------------------------------------------------- tread


@dataclass
class TreadRaw:
    lugs: list[dict]  # {outer: px poly, inner: px poly|None, faces: n, conf, kind}
    regions: list[dict]
    face_labels: np.ndarray | None  # crop label image (for material-zone lookup)
    offset: tuple[int, int]
    notes: list[str] = field(default_factory=list)

    def face_polygon_at(self, pt: tuple[float, float], search: int = 6) -> np.ndarray | None:
        if self.face_labels is None:
            return None
        x, y = int(round(pt[0] - self.offset[0])), int(round(pt[1] - self.offset[1]))
        H, W = self.face_labels.shape
        best = 0
        for rr in range(search + 1):
            ys, xs = (
                slice(max(0, y - rr), min(H, y + rr + 1)),
                slice(max(0, x - rr), min(W, x + rr + 1)),
            )
            win = self.face_labels[ys, xs]
            vals = win[win > 0]
            if vals.size:
                best = int(np.bincount(vals).argmax())
                break
        if not best:
            return None
        return _contour_of(self.face_labels == best, self.offset)


def extract_tread_linework(plan: PlanGeometry, masks: Masks, cfg: Config) -> TreadRaw:
    """Lugs from line drawings via the face graph.

    Faces = white regions enclosed by strokes inside the outline. Background faces are the
    base area and channel bands (large, or touching the outline, or long and thin). Every
    connected group of the remaining faces (adjacent across a single stroke) is one closed
    shape; a group of 2+ faces is a double-line shape (lug wall + top face) -> "lug", a
    single face is a "region" (could be a flat lug or a pocket).
    """
    v, pad = plan.view, plan.pad
    notes: list[str] = []
    sw = plan.stroke_px
    # Red strokes crossing a lug (section lines, leaders) cut gaps into the black strokes.
    # Patch only those gaps: red pixels next to black ink. Red elsewhere is not a wall (a
    # dashed section line must not slice background faces into lug-like pieces).
    red_d = cv2.dilate(masks.red.astype(np.uint8), disk(2)) > 0
    near_black = cv2.dilate(masks.black.astype(np.uint8), disk(4)) > 0
    ink, _ = _crop_grown(v, masks.black | masks.yellow | (red_d & near_black), pad, plan.grow)
    ink = cv2.morphologyEx(ink.astype(np.uint8), cv2.MORPH_CLOSE, disk(1)) > 0
    inside = cv2.erode(plan.filled.astype(np.uint8), disk(max(1, int(round(sw)) + 1))) > 0
    white = ~ink & inside
    nlab, lab = cv2.connectedComponents(white.astype(np.uint8), connectivity=4)
    if nlab <= 1:
        return TreadRaw([], [], None, plan.offset, ["no faces inside outline"])
    idx = np.arange(1, nlab)
    area = np.bincount(lab.ravel(), minlength=nlab).astype(np.float64)
    dt = cv2.distanceTransform(white.astype(np.uint8), cv2.DIST_L2, 3)
    inrad = np.zeros(nlab)
    inrad[1:] = ndi.maximum(dt, lab, idx)
    rim = (cv2.dilate((~inside).astype(np.uint8), disk(2)) > 0) & white
    touches = np.zeros(nlab, bool)
    touches[1:] = ndi.maximum(rim.astype(np.uint8), lab, idx) > 0
    outline_area = float(plan.filled.sum())
    a_min = max(12.0, cfg.tread.min_face_area_frac * outline_area)
    a_max = cfg.tread.max_lug_area_frac * outline_area
    valid = (area >= a_min) & (inrad >= cfg.tread.min_inradius_px)
    valid[0] = False
    lab = np.where(valid[lab], lab, 0)  # tiny / hairline faces are stroke noise
    objs = ndi.find_objects(lab)
    # background faces: base area, bands across the sole, anything touching the outline
    width_px = plan.max_width_px
    background = np.zeros(nlab, bool)
    for i in np.nonzero(valid)[0]:
        sl = objs[i - 1]
        if sl is None:
            continue
        if touches[i] or area[i] > a_max:
            background[i] = True
            continue
        mi = (lab[sl] == i).astype(np.uint8)
        cnts, _ = cv2.findContours(mi, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if cnts:
            (_, _), (rw, rh), _ = cv2.minAreaRect(max(cnts, key=cv2.contourArea))
            long_, short = max(rw, rh), max(1.0, min(rw, rh))
            if long_ > 0.35 * width_px and long_ / short > 5:
                background[i] = True
    fg = valid & ~background
    k = int(math.ceil(sw)) + 2
    kern = disk(k)
    min_shared = max(3, 2 * k)
    H, W = lab.shape
    parent = {int(i): int(i) for i in np.nonzero(fg)[0]}

    def find(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    for i in parent:
        sl = objs[i - 1]
        y0, y1 = max(0, sl[0].start - k - 1), min(H, sl[0].stop + k + 1)
        x0, x1 = max(0, sl[1].start - k - 1), min(W, sl[1].stop + k + 1)
        sub = lab[y0:y1, x0:x1]
        dil = cv2.dilate((sub == i).astype(np.uint8), kern) > 0
        nb = sub[dil & (sub != i) & (sub > 0)]
        if not nb.size:
            continue
        ids, cnts = np.unique(nb, return_counts=True)
        for j, c in zip(ids, cnts, strict=True):
            j = int(j)
            if c >= min_shared and j in parent:
                ri, rj = find(i), find(j)
                if ri != rj:
                    parent[ri] = rj
    groups: dict[int, list[int]] = {}
    for i in parent:
        groups.setdefault(find(i), []).append(i)

    lugs: list[dict] = []
    regions: list[dict] = []
    for members in groups.values():
        ys0 = min(objs[j - 1][0].start for j in members)
        ys1 = max(objs[j - 1][0].stop for j in members)
        xs0 = min(objs[j - 1][1].start for j in members)
        xs1 = max(objs[j - 1][1].stop for j in members)
        m = k + 2
        ys0, xs0 = max(0, ys0 - m), max(0, xs0 - m)
        ys1, xs1 = min(H, ys1 + m), min(W, xs1 + m)
        sub = np.isin(lab[ys0:ys1, xs0:xs1], members)
        U = largest_component(
            fill_holes(cv2.morphologyEx(sub.astype(np.uint8), cv2.MORPH_CLOSE, disk(k)) > 0)
        )
        cu, _ = cv2.findContours(U.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
        if not cu:
            continue
        cu = max(cu, key=cv2.contourArea)
        au = float(cv2.contourArea(cu))
        hull = cv2.contourArea(cv2.convexHull(cu)) or 1.0
        if au > a_max or au / hull < cfg.tread.min_solidity:
            continue
        off = np.array([xs0, ys0], dtype=np.float64)
        outer = simplify(as_xy(cu) + off, 0.8, True)
        if len(members) >= 2:
            top = max(members, key=lambda j: area[j])
            ct, _ = cv2.findContours(
                (lab[ys0:ys1, xs0:xs1] == top).astype(np.uint8),
                cv2.RETR_EXTERNAL,
                cv2.CHAIN_APPROX_NONE,
            )
            inner = simplify(as_xy(max(ct, key=cv2.contourArea)) + off, 0.8, True) if ct else None
            match = (
                cv2.matchShapes(max(ct, key=cv2.contourArea), cu, cv2.CONTOURS_MATCH_I1, 0)
                if ct
                else 1.0
            )
            conf = float(np.clip(0.7 - 0.5 * match, 0.3, 0.7))
            lugs.append(
                {
                    "outer": outer,
                    "inner": inner,
                    "faces": len(members),
                    "conf": conf,
                    "kind": "lug",
                    "area": au,
                    "nesting": 2,
                }
            )
        elif au >= 4 * a_min and au / hull >= 0.6:
            regions.append({"outer": outer, "conf": 0.3, "kind": "region", "area": au})
    notes.append(
        f"faces inside outline: {int(valid.sum())} ({int(background.sum())} background); "
        f"closed shapes: {len(lugs)} multi-face (lugs), {len(regions)} single-face (regions)"
    )
    off = plan.offset
    for d in lugs + regions:
        d["outer"] = d["outer"] + off
        if d.get("inner") is not None:
            d["inner"] = d["inner"] + off
    return TreadRaw(lugs, regions, lab, off, notes)


def extract_tread_shaded(plan: PlanGeometry, rgb: np.ndarray, cfg: Config) -> TreadRaw:
    """Best effort on shaded renders: closed edge-bounded regions inside the outline."""
    v, pad = plan.view, plan.pad
    x0, y0, x1, y1 = _grown_box(v, rgb.shape, plan.grow)
    gray = cv2.cvtColor(rgb[y0:y1, x0:x1], cv2.COLOR_RGB2GRAY)
    gray = np.pad(gray, pad, constant_values=255)
    inside = cv2.erode(plan.filled.astype(np.uint8), disk(6)) > 0
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(gray)
    edges = cv2.Canny(cv2.GaussianBlur(clahe, (5, 5), 0), 30, 90)
    edges = cv2.dilate(edges, disk(1)) > 0
    white = ~edges & inside
    n, lab, stats, _ = cv2.connectedComponentsWithStats(white.astype(np.uint8), connectivity=4)
    oa = float(plan.filled.sum())
    regions = []
    for i in range(1, n):
        a = stats[i, cv2.CC_STAT_AREA]
        if not 0.002 * oa <= a <= 0.05 * oa:
            continue
        m = lab == i
        c = _contour_of(m, (0, 0))
        if c is None:
            continue
        hull = cv2.contourArea(cv2.convexHull(c.astype(np.float32))) or 1.0
        if a / hull < 0.75:
            continue
        regions.append({"outer": c + plan.offset, "conf": 0.2, "kind": "region", "area": float(a)})
    return TreadRaw(
        [],
        regions,
        lab,
        plan.offset,
        [f"shaded render: {len(regions)} edge-bounded regions (best effort)"],
    )


# --------------------------------------------------------------------------- side view


@dataclass
class SideRaw:
    view: ViewCandidate
    stations_px: np.ndarray  # coordinate along the long axis for each sample (page px)
    bottom_px: np.ndarray  # ground-side edge coordinate per station (page px, perpendicular axis)
    top_px: np.ndarray | None
    vertical: bool
    ground_side: str  # lo | hi (smaller or larger perpendicular coordinate)
    ground_line_px: float | None
    heel_at_max: bool  # heel at the larger station coordinate
    notes: list[str] = field(default_factory=list)


def extract_side(
    view: ViewCandidate,
    masks: Masks,
    plan: PlanGeometry | None,
    cfg: Config,
    text_boxes: list[tuple[int, int, int, int]] = (),
) -> SideRaw | None:
    notes: list[str] = []
    x0, y0, x1, y1 = view.bbox
    ink = _crop(view, masks.black | masks.dark)
    filled = view.filled if view.filled is not None else np.zeros_like(ink)
    for bx0, by0, bx1, by1 in text_boxes:  # handwritten labels next to the view
        sy = slice(max(0, by0 - y0 - 2), max(0, by1 - y0 + 2))
        sx = slice(max(0, bx0 - x0 - 2), max(0, bx1 - x0 + 2))
        if filled[sy, sx].size and filled[sy, sx].mean() > 0.3:
            continue  # "text" inside the drawing itself is texture, not a label
        ink[sy, sx] = False
    vertical = view.h >= view.w
    long_len = max(view.w, view.h)
    # A ground/reference line runs (almost) the whole length of the view; the sole's own
    # straight edge segments are shorter. Collinear pieces are pooled before the test.
    lines = long_straight_lines(ink, max(20, int(0.15 * long_len)))
    pieces: list[tuple[float, float, float, np.ndarray]] = []  # (pos, start, end, mask)
    for m in lines:
        ys, xs = np.nonzero(m)
        is_vert = (ys.max() - ys.min()) > (xs.max() - xs.min())
        if is_vert == vertical:
            pos = float(xs.mean() if vertical else ys.mean())
            a0, a1 = (ys.min(), ys.max()) if vertical else (xs.min(), xs.max())
            pieces.append((pos, float(a0), float(a1), m))
    par: list[float] = []
    ref_masks: list[np.ndarray] = []
    used_p = [False] * len(pieces)
    for i, (pos, _, _, _) in enumerate(pieces):
        if used_p[i]:
            continue
        group = [j for j, q in enumerate(pieces) if not used_p[j] and abs(q[0] - pos) <= 3]
        for j in group:
            used_p[j] = True
        cover = sum(pieces[j][2] - pieces[j][1] for j in group)
        if cover >= 0.7 * long_len:
            par.append(float(np.mean([pieces[j][0] for j in group])))
            ref_masks += [pieces[j][3] for j in group]
    nolines = ink.copy()
    for m in ref_masks:
        nolines &= ~(cv2.dilate(m.astype(np.uint8), disk(2)) > 0)
    dil = cv2.dilate(nolines.astype(np.uint8), disk(3)) > 0
    n, lab, stats, _ = cv2.connectedComponentsWithStats(dil.astype(np.uint8))
    if n <= 1:
        return None
    main = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
    mx, my, mw, mh = stats[main, :4]
    keep = np.zeros(n, bool)
    main_area = stats[main, cv2.CC_STAT_AREA]
    for i in range(1, n):
        x, y, w, h = stats[i, :4]
        ix = max(0, min(x + w, mx + mw) - max(x, mx))
        iy = max(0, min(y + h, my + mh) - max(y, my))
        # pieces of the same drawing only; handwritten labels nearby are small
        if i == main or (ix * iy >= 0.5 * w * h and stats[i, cv2.CC_STAT_AREA] >= 0.05 * main_area):
            keep[i] = True
    sil = nolines & keep[lab]
    # stations along the long axis
    lo, hi, cnt = _edge_profiles(sil, vertical)
    # rows cut by a crossing annotation line (a section line drawn across the view) hold
    # almost no ink: treat them as gaps and interpolate instead of trusting their extremes
    med = median_filter(np.nan_to_num(cnt), size=31, mode="nearest")
    slit = (cnt < 0.25 * med) & (med > 0)
    if slit.any():
        lo[slit] = np.nan
        hi[slit] = np.nan
        notes.append(f"{int(slit.sum())} stations interpolated across crossing annotation lines")
    valid = ~np.isnan(lo)
    if valid.sum() < 20:
        return None
    # keep the longest run of stations where the sole has real width (drops leader lines and
    # labels hanging off the ends of the view)
    width = np.where(valid, hi - lo, 0.0)
    body = width >= 0.15 * float(np.median(width[valid]))
    body = body | (np.isnan(lo) & ~valid)  # interpolated gaps do not break the run
    best, cur, best_rng = 0, 0, (0, len(body) - 1)
    start = 0
    for i, b in enumerate(np.append(body, False)):
        if b:
            if cur == 0:
                start = i
            cur += 1
        else:
            if cur > best:
                best, best_rng = cur, (start, i - 1)
            cur = 0
    keep_rng = np.zeros_like(valid)
    keep_rng[best_rng[0] : best_rng[1] + 1] = True
    if (valid & ~keep_rng).sum() > 0:
        notes.append(f"trimmed {int((valid & ~keep_rng).sum())} thin end stations (leaders/labels)")
    lo = np.where(keep_rng, lo, np.nan)
    hi = np.where(keep_rng, hi, np.nan)
    valid = ~np.isnan(lo)
    s_idx = np.nonzero(valid | (keep_rng & slit))[0] if slit.any() else np.nonzero(valid)[0]
    s0, s1 = s_idx.min(), s_idx.max()
    lo, hi = _interp_nan(lo[s0 : s1 + 1]), _interp_nan(hi[s0 : s1 + 1])
    stations = np.arange(s0, s1 + 1, dtype=np.float64)
    # ground side
    mid = float(np.nanmedian((lo + hi) / 2))
    gl = None
    if par:
        # a straight reference line parallel to the view, outside the sole's middle
        cand = [(abs(p - mid), p) for p in par]
        far = [c for c in cand if c[0] > 0.25 * float(np.nanmedian(hi - lo))]
        if far:
            gl = max(far)[1]
    if gl is not None:
        ground = "lo" if gl < mid else "hi"
        notes.append("ground side from straight reference line")
    else:
        # The ground side lies along its supporting line for a long stretch (contact patch,
        # drawn ground line or a row of lug tips); the upper edge only touches it at points.
        tol = max(2.0, 0.004 * len(lo))
        c_lo, c_hi = contact_fraction(lo, -1.0, tol), contact_fraction(hi, 1.0, tol)
        if abs(c_lo - c_hi) >= 0.08:
            ground = "lo" if c_lo > c_hi else "hi"
            notes.append(
                f"ground side from contact with supporting line (lo {c_lo:.2f} vs hi {c_hi:.2f})"
            )
        else:
            o_lo, o_hi = oscillations(lo), oscillations(hi)
            ground = "lo" if o_lo >= o_hi else "hi"
            notes.append(
                f"ground side from lug roughness (lo {o_lo:.2f} vs hi {o_hi:.2f}); contact inconclusive"
            )
    # heel end
    heel_at_max = None
    if plan is not None:
        a = plan.frame.ax
        plan_vertical = abs(a[1]) > abs(a[0])
        if plan_vertical == vertical:
            comp = a[1] if vertical else a[0]
            heel_at_max = comp < 0  # toe towards smaller coordinates -> heel at larger
            notes.append("heel end taken from the plan view (views drawn in the same orientation)")
    if heel_at_max is None:
        th = hi - lo
        k = max(3, int(0.15 * len(th)))
        heel_at_max = float(np.mean(th[-k:])) > float(np.mean(th[:k]))
        notes.append("heel end = thicker end of the side view")
    off_s = y0 if vertical else x0
    off_p = x0 if vertical else y0
    bottom = (lo if ground == "lo" else hi) + off_p
    top = (hi if ground == "lo" else lo) + off_p
    return SideRaw(
        view,
        stations + off_s,
        bottom,
        top,
        vertical,
        ground,
        (gl + off_p) if gl is not None else None,
        bool(heel_at_max),
        notes,
    )


def side_affine(side: SideRaw, k: float) -> tuple[float, float, float, float, float, float]:
    """Affine (a..f) mapping page px (u, v) to side-profile (X, Z) mm, consistent with
    side_to_xz except for the small ground-tilt correction."""
    s = side.stations_px
    smin, smax = float(s.min()), float(s.max())
    sign = 1.0 if side.ground_side == "lo" else -1.0
    ref = side.ground_line_px
    if ref is None:
        ref = float(side.bottom_px.min()) if sign > 0 else float(side.bottom_px.max())
    sx, cx = (-k, smax * k) if side.heel_at_max else (k, -smin * k)
    if side.vertical:  # station = v (row), perpendicular = u (column)
        return 0.0, sx, cx, sign * k, 0.0, -sign * ref * k
    return sx, 0.0, cx, 0.0, sign * k, -sign * ref * k


def side_to_xz(
    side: SideRaw, length_mm: float
) -> tuple[np.ndarray, np.ndarray | None, dict, float]:
    """Convert to (X, Z) mm with heel at X=0 and ground contact at Z=0. Returns bottom, top,
    metrics dict, mm_per_px."""
    s = side.stations_px
    span = float(s.max() - s.min())
    k = length_mm / span if span > 0 else 1.0
    X = (s.max() - s) * k if side.heel_at_max else (s - s.min()) * k
    sign = 1.0 if side.ground_side == "lo" else -1.0  # z grows away from ground into the sole
    ref = side.ground_line_px
    if ref is None:
        ref = float(side.bottom_px.min()) if sign > 0 else float(side.bottom_px.max())
    zb = sign * (side.bottom_px - ref) * k
    zt = sign * (side.top_px - ref) * k if side.top_px is not None else None
    order = np.argsort(X)
    X, zb = X[order], zb[order]
    zt = zt[order] if zt is not None else None
    # ground plane = longest lower-hull edge of the bottom curve
    pts = np.column_stack([X, zb])
    hull = cv2.convexHull(pts.astype(np.float32)).reshape(-1, 2)
    best, best_len = None, -1.0
    for i in range(len(hull)):
        p, q = hull[i], hull[(i + 1) % len(hull)]
        if abs(q[0] - p[0]) < 1e-6:
            continue
        m = (q[1] - p[1]) / (q[0] - p[0])
        b = p[1] - m * p[0]
        if np.all(zb >= m * X + b - 0.5):  # lower edge
            ln = abs(q[0] - p[0])
            if ln > best_len:
                best, best_len = (m, b, min(p[0], q[0]), max(p[0], q[0])), ln
    metrics: dict = {}
    if best is not None:
        m, b, xa, xb = best
        zb = zb - (m * X + b)
        if zt is not None:
            zt = zt - (m * X + b)
        metrics["rocker_apex_x"] = float(xb)
        metrics["heel_contact_x"] = float(xa)
        metrics["ground_tilt_deg"] = math.degrees(math.atan(m))
    n = len(X)
    L = X.max()

    def z_at(f: float) -> float:
        # the extreme end rows often hold other parts of the drawing (heel counter, upper),
        # so spring/lift are read slightly inside the ends
        i = int(np.clip(np.searchsorted(X, f * L), 0, n - 1))
        return float(zb[i])

    metrics["toe_spring"] = z_at(0.98)
    metrics["heel_lift"] = z_at(0.02)
    if zt is not None:

        def at(f):
            i = int(np.clip(np.searchsorted(X, f * L), 0, n - 1))
            return float(zt[i] - zb[i])

        hs, fs = at(0.12), at(0.70)
        if 3 <= hs <= 80 and 3 <= fs <= 80:
            metrics["heel_stack"] = hs
            metrics["forefoot_stack"] = fs
            metrics["drop"] = hs - fs
            metrics["heel_pitch_deg"] = math.degrees(math.atan2(hs - fs, 0.58 * L))
    return (
        np.column_stack([X, zb]),
        (np.column_stack([X, zt]) if zt is not None else None),
        metrics,
        k,
    )


# --------------------------------------------------------------------------- sections


@dataclass
class SectionRaw:
    view: ViewCandidate
    contour_px: np.ndarray  # closed, page px
    vertical: bool  # long axis vertical on the page
    ground_side: str  # lo | hi
    s_heel_at_max: bool
    thickness_px: np.ndarray  # material thickness per station (px), outline stroke removed
    span_px: float
    notes: list[str] = field(default_factory=list)
    stroke_px: float = 0.0


def extract_section(
    view: ViewCandidate,
    masks: Masks,
    plan: PlanGeometry | None,
    cfg: Config,
    text_boxes: list[tuple[int, int, int, int]] = (),
) -> SectionRaw | None:
    notes: list[str] = []
    pad = 12  # > largest closing radius
    hatched = view.counts.get("blue", 0) > 0.05 * max(1, view.counts.get("red", 0))
    # Hatching in photos/renders is often too pale to register as blue; inside a hatched
    # section view the gray strokes are hatch, so they count as section material too.
    base = masks.red | masks.blue | (masks.black if hatched else np.zeros_like(masks.red))
    ink = _crop(view, base, pad)
    x0, y0 = view.bbox[0] - pad, view.bbox[1] - pad
    for bx0, by0, bx1, by1 in text_boxes:  # dimension text and titles are not material
        ink[
            max(0, by0 - y0 - 2) : max(0, by1 - y0 + 2), max(0, bx0 - x0 - 2) : max(0, bx1 - x0 + 2)
        ] = False
    vertical_view = view.h >= view.w
    tries = []
    for r in (2, 3, 5, 8):
        m = cv2.morphologyEx(ink.astype(np.uint8), cv2.MORPH_CLOSE, disk(r)) > 0
        f = fill_holes(m)
        f = cv2.morphologyEx(f.astype(np.uint8), cv2.MORPH_OPEN, disk(3 if hatched else 2)) > 0
        tries.append((r, _aligned_union(f, vertical_view)))
    best_area = max(float(f.sum()) for _, f in tries)
    if best_area < 100:
        return None
    # smallest radius that reaches 90% of the best fill: closes gaps in pale outlines without
    # smearing over lug teeth more than needed
    r, solid = next((r, f) for r, f in tries if f.sum() >= 0.9 * best_area)
    notes.append(f"section profile filled with closing radius {r}px")
    solid = _bridge_pieces(solid, notes)
    contour = _contour_of(solid, (view.bbox[0] - pad, view.bbox[1] - pad))
    if contour is None:
        return None
    vertical = view.h >= view.w
    lo, hi, cnt = _edge_profiles(solid, vertical)
    ok = ~np.isnan(lo)
    lo, hi, cnt = lo[ok], hi[ok], cnt[ok]
    o_lo, o_hi = oscillations(lo, 0.003), oscillations(hi, 0.003)
    ground = "lo" if o_lo >= o_hi else "hi"
    notes.append(f"ground side from roughness (lo {o_lo:.2f} vs hi {o_hi:.2f})")
    heel_at_max = True
    if plan is not None and vertical:
        a = plan.frame.ax
        if abs(a[1]) > abs(a[0]):
            heel_at_max = a[1] < 0
    # The filled profile includes the outline stroke (half a stroke on each face), so the
    # material thickness is the run length minus one stroke width.
    sw = stroke_width(_crop(view, masks.red, pad))
    thick = np.clip(cnt - sw, 0, None)
    notes.append(f"thickness corrected for outline stroke ({sw:.1f}px)")
    return SectionRaw(
        view, contour, vertical, ground, heel_at_max, thick, float(ok.sum()), notes, sw
    )


def _bridge_pieces(solid: np.ndarray, notes: list[str]) -> np.ndarray:
    """Join separate pieces with one short stroke each (closest pixel pair), so the profile
    is a single closed contour without thickening anything else."""
    n, lab, stats, _ = cv2.connectedComponentsWithStats(solid.astype(np.uint8), connectivity=8)
    if n <= 2:
        return solid
    from scipy.spatial import cKDTree

    out = solid.astype(np.uint8).copy()
    main = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
    dt = cv2.distanceTransform(solid.astype(np.uint8), cv2.DIST_L2, 3)
    width = max(3, int(round(2 * np.median(dt[solid]))))
    joined = {main}
    for _ in range(n - 2):
        jm = np.isin(lab, list(joined))
        ys, xs = np.nonzero(jm)
        tree = cKDTree(np.column_stack([xs, ys]))
        best = None
        for i in range(1, n):
            if i in joined:
                continue
            py, px = np.nonzero(lab == i)
            sub = max(1, len(px) // 400)
            d, j = tree.query(np.column_stack([px[::sub], py[::sub]]))
            k = int(np.argmin(d))
            if best is None or d[k] < best[0]:
                best = (
                    d[k],
                    i,
                    (int(px[::sub][k]), int(py[::sub][k])),
                    (int(xs[j[k]]), int(ys[j[k]])),
                )
        if best is None:
            break
        _, i, p, q = best
        cv2.line(out, p, q, 1, width)
        joined.add(i)
    notes.append(f"joined {n - 2} break(s) in the section outline with short bridges")
    return out > 0


def _aligned_union(mask: np.ndarray, vertical: bool) -> np.ndarray:
    """Largest component plus other big pieces lying along the same long axis (a section
    profile drawn with a break in its outline falls apart into a few such pieces)."""
    n, lab, stats, _ = cv2.connectedComponentsWithStats(mask.astype(np.uint8), connectivity=8)
    if n <= 1:
        return np.zeros_like(mask, dtype=bool)
    areas = stats[1:, cv2.CC_STAT_AREA]
    main = 1 + int(np.argmax(areas))
    mx, my, mw, mh = stats[main, :4]
    keep = np.zeros(n, bool)
    keep[main] = True
    for i in range(1, n):
        if i == main or stats[i, cv2.CC_STAT_AREA] < 0.05 * areas.max():
            continue
        x, y, w, h = stats[i, :4]
        # perpendicular overlap with the main piece, and the piece must *extend* the profile
        # along the long axis (a title or label sitting inside the profile's box does not)
        if vertical:
            ov = min(x + w, mx + mw) - max(x, mx)
            outside = max(0, my - y) + max(0, (y + h) - (my + mh))
            if ov >= 0.3 * min(w, mw) and outside >= 0.5 * h:
                keep[i] = True
        else:
            ov = min(y + h, my + mh) - max(y, my)
            outside = max(0, mx - x) + max(0, (x + w) - (mx + mw))
            if ov >= 0.3 * min(h, mh) and outside >= 0.5 * w:
                keep[i] = True
    return keep[lab]


def section_local(sec: SectionRaw, mm_per_px: float) -> np.ndarray:
    """Contour in the section's local frame (s along the long axis from the heel / page-left
    end, z up from the ground-side extreme), mm."""
    c = sec.contour_px
    if sec.vertical:
        s_px, p_px = c[:, 1], c[:, 0]
    else:
        s_px, p_px = c[:, 0], c[:, 1]
    s = (s_px.max() - s_px) if (sec.vertical and sec.s_heel_at_max) else (s_px - s_px.min())
    if sec.ground_side == "lo":
        z = p_px - p_px.min()
    else:
        z = p_px.max() - p_px
    if not sec.vertical:  # image y grows downwards; ground "hi" means bottom of the page
        pass
    return ensure_ccw(np.column_stack([s, z]) * mm_per_px)


def section_measures(sec: SectionRaw, mm_per_px: float) -> dict[str, float]:
    t = sec.thickness_px * mm_per_px
    n = len(t)
    core = t[int(0.05 * n) : max(int(0.95 * n), int(0.05 * n) + 1)]
    out = {
        "min_thickness": float(np.min(core)),
        "p25_thickness": float(np.percentile(core, 25)),
        "median_thickness": float(np.median(core)),
        "p95_thickness": float(np.percentile(core, 95)),
        "max_thickness": float(np.max(core)),
    }
    if out["max_thickness"] <= 15.0:  # outsole-only profile: base + lugs
        base = out["p25_thickness"]
        out["base_thickness"] = base
        out["lug_depth"] = max(0.0, out["p95_thickness"] - base)
    return out


# --------------------------------------------------------------------------- section lines


@dataclass
class SectionLineRaw:
    path_px: np.ndarray  # polyline, page px
    label: str | None
    label_confident: bool
    orientation: str  # longitudinal | transverse | unknown


def _join_kinked(lines: list[np.ndarray], tol: float) -> list[np.ndarray]:
    """Join two nearly parallel straight pieces that overlap/cross each other (a hand-drawn
    line made of two strokes with a slight kink) into one bent path through their crossing."""
    lines = [np.asarray(x, dtype=np.float64) for x in lines]
    merged = True
    while merged:
        merged = False
        for i in range(len(lines)):
            for j in range(i + 1, len(lines)):
                P, Q = lines[i], lines[j]
                if len(P) != 2 or len(Q) != 2:
                    continue
                d1, d2 = P[1] - P[0], Q[1] - Q[0]
                n1, n2 = np.linalg.norm(d1), np.linalg.norm(d2)
                if n1 < 1 or n2 < 1 or abs(float(d1 @ d2)) / (n1 * n2) < 0.98:
                    continue
                den = d1[0] * d2[1] - d1[1] * d2[0]
                if abs(den) < 1e-9:
                    continue
                w = Q[0] - P[0]
                t = (w[0] * d2[1] - w[1] * d2[0]) / den
                u = (w[0] * d1[1] - w[1] * d1[0]) / den
                if not (-tol / n1 <= t <= 1 + tol / n1 and -tol / n2 <= u <= 1 + tol / n2):
                    continue
                X = P[0] + t * d1
                far1 = P[0] if t > 0.5 else P[1]
                far2 = Q[0] if u > 0.5 else Q[1]
                if np.linalg.norm(far1 - X) < 0.2 * n1 or np.linalg.norm(far2 - X) < 0.2 * n2:
                    continue  # one piece is mostly beyond the crossing: not a kink
                lines[i] = np.array([far1, X, far2])
                del lines[j]
                merged = True
                break
            if merged:
                break
    return lines


def find_section_lines(
    masks: Masks,
    plan: PlanGeometry,
    letter_callouts: list[tuple[str, tuple[float, float]]],
    text_boxes: list[tuple[int, int, int, int]],
    other_views: list[tuple[int, int, int, int]] = (),
) -> list[SectionLineRaw]:
    v = plan.view
    H, W = masks.red.shape
    L = plan.length_px
    m = int(0.12 * L)
    x0, y0 = max(0, v.bbox[0] - m), max(0, v.bbox[1] - m)
    x1, y1 = min(W, v.bbox[2] + m), min(H, v.bbox[3] + m)
    red = masks.red[y0:y1, x0:x1].copy()
    for bx0, by0, bx1, by1 in text_boxes:  # drop text so letters don't make segments
        red[
            max(0, by0 - y0 - 2) : max(0, by1 - y0 + 2), max(0, bx0 - x0 - 2) : max(0, bx1 - x0 + 2)
        ] = False
    for bx0, by0, bx1, by1 in other_views:  # red inside side / section views is theirs
        red[max(0, by0 - y0) : max(0, by1 - y0), max(0, bx0 - x0) : max(0, bx1 - x0)] = False
    segs = cv2.HoughLinesP(
        red.astype(np.uint8) * 255,
        1,
        np.pi / 360,
        threshold=30,
        minLineLength=int(0.07 * L),
        maxLineGap=int(0.04 * L),
    )
    if segs is None:
        return []
    segs = np.asarray(segs).reshape(-1, 4).astype(np.float64) + [x0, y0, x0, y0]
    # merge collinear duplicates
    clusters: list[dict] = []
    off_tol = max(8.0, 0.02 * L)  # hand-drawn dashed lines wobble by several px
    for sx0, sy0, sx1, sy1 in sorted(
        segs.tolist(), key=lambda s: -math.hypot(s[2] - s[0], s[3] - s[1])
    ):
        d = np.array([sx1 - sx0, sy1 - sy0])
        ln = np.linalg.norm(d)
        if ln < 1:
            continue
        u = d / ln
        for c in clusters:
            # offsets measured with the *cluster's* normal so direction sign cannot matter
            if (
                abs(float(c["u"] @ u)) > 0.9975
                and abs(float(c["n"] @ [sx0, sy0]) - c["off"]) < off_tol
                and abs(float(c["n"] @ [sx1, sy1]) - c["off"]) < off_tol
            ):
                c["pts"] += [(sx0, sy0), (sx1, sy1)]
                break
        else:
            nrm = np.array([-u[1], u[0]])
            clusters.append(
                {"u": u, "n": nrm, "off": float(nrm @ [sx0, sy0]), "pts": [(sx0, sy0), (sx1, sy1)]}
            )
    lines: list[np.ndarray] = []
    for c in clusters:
        p = np.array(c["pts"])
        t = p @ c["u"]
        lines.append(np.array([p[np.argmin(t)], p[np.argmax(t)]]))
    tol = 0.1 * L
    lines = _join_kinked(lines, tol)
    # chain segments whose ends are close (jogged section lines)
    used = [False] * len(lines)
    paths = []
    for i in range(len(lines)):
        if used[i]:
            continue
        used[i] = True
        path = [q for q in lines[i]]
        grown = True
        while grown:
            grown = False
            for j in range(len(lines)):
                if used[j]:
                    continue
                Q = lines[j]
                for end in (0, -1):
                    e = path[end]
                    # direction of the path at this end, pointing outwards
                    d_end = (path[-1] - path[-2]) if end == -1 else (path[0] - path[1])
                    for cand in (Q, Q[::-1]):
                        d_new = cand[1] - cand[0]
                        cosang = float(d_end @ d_new) / (
                            np.linalg.norm(d_end) * np.linalg.norm(d_new) + 1e-9
                        )
                        # jogs bend ~30 deg; crossing section lines meet at ~90 deg
                        if np.linalg.norm(cand[0] - e) <= tol and cosang >= 0.5:
                            if end == -1:
                                path += list(cand)
                            else:
                                path = list(cand[::-1]) + path
                            used[j] = True
                            grown = True
                            break
                    if used[j]:
                        break
        P = np.array(path)
        if polyline_length(P) < 0.25 * L:
            continue
        # a section line cuts across the sole: most of it lies inside the outline
        dense = resample(P, 200, closed=False)
        inside = np.mean([point_in_poly(plan.contour_px, q) for q in dense])
        if inside >= 0.35:
            paths.append(P)
    # drop paths that run along a longer path (a second Hough trace of the same wobbly line)
    paths.sort(key=lambda P: -polyline_length(P))
    kept: list[np.ndarray] = []
    for P in paths:
        dense = resample(P, 60, closed=False)
        dup = False
        for K in kept:
            kd = resample(K, 400, closed=False)
            d = np.min(np.linalg.norm(dense[:, None, :] - kd[None, :, :], axis=2), axis=1)
            if np.all(d <= 0.03 * L):
                dup = True
                break
        if not dup:
            kept.append(P)
    paths = kept
    out = []
    ax = plan.frame.ax
    for P in paths:
        d = P[-1] - P[0]
        cosang = abs(float(d @ ax)) / (np.linalg.norm(d) + 1e-9)
        orient = "longitudinal" if cosang > 0.7 else ("transverse" if cosang < 0.4 else "unknown")
        # label: single-letter callouts near the line ends / on its extension
        label, conf = None, False
        hits = []
        u = d / (np.linalg.norm(d) + 1e-9)
        nrm = np.array([-u[1], u[0]])
        for letter, (cx, cy) in letter_callouts:
            q = np.array([cx, cy])
            perp = (
                abs(float((q - P[0]) @ nrm))
                if len(P) == 2
                else min(abs(float((q - P[0]) @ nrm)), abs(float((q - P[-1]) @ nrm)))
            )
            near_end = min(np.linalg.norm(q - P[0]), np.linalg.norm(q - P[-1]))
            if perp <= 0.04 * L or near_end <= 0.08 * L:
                hits.append(letter)
        if hits:
            vals, cnts = np.unique(hits, return_counts=True)
            label = str(vals[np.argmax(cnts)])
            conf = int(cnts.max()) >= 2
        out.append(SectionLineRaw(P, label, conf, orient))
    # fallback labels: longitudinal -> A, transverse toe->heel -> B, C, ...
    taken = {s.label for s in out if s.label}
    letters = iter(ch for ch in "ABCDEFGH" if ch not in taken)

    def toe_pos(s: SectionLineRaw) -> float:
        return -float(plan.frame.to_frame(s.path_px.mean(axis=0, keepdims=True))[0, 0])

    for s in sorted(out, key=lambda s: (s.orientation != "longitudinal", toe_pos(s))):
        if s.label is None:
            s.label = next(letters, "?")
    return out


# --------------------------------------------------------------------------- logos


def find_logos(view: ViewCandidate, masks: Masks) -> list[dict]:
    y = _crop(view, masks.yellow)
    if y.sum() < 30:
        return []
    m = cv2.morphologyEx(y.astype(np.uint8), cv2.MORPH_CLOSE, disk(4)) > 0
    m = fill_holes(m)
    n, lab, stats, _ = cv2.connectedComponentsWithStats(m.astype(np.uint8))
    out = []
    for i in range(1, n):
        if stats[i, cv2.CC_STAT_AREA] < 0.3 * stats[1:, cv2.CC_STAT_AREA].max():
            continue
        c = _contour_of(lab == i, (view.bbox[0], view.bbox[1]))
        if c is None:
            continue
        (cx, cy), (w, h), ang = cv2.minAreaRect(c.astype(np.float32))
        out.append(
            {"center": (cx, cy), "size": (w, h), "angle": ang, "polygon": simplify(c, 1.0, True)}
        )
    return out


def resample_curve(p: np.ndarray, n: int, closed: bool) -> np.ndarray:
    return resample(p, n, closed)
