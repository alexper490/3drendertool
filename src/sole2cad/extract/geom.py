"""Polyline / polygon utilities shared by the raster and vector extractors."""

from __future__ import annotations

import math
from dataclasses import dataclass

import cv2
import numpy as np
from scipy.interpolate import splev, splprep
from scipy.ndimage import gaussian_filter1d


def as_xy(c) -> np.ndarray:
    a = np.asarray(c, dtype=np.float64)
    return a.reshape(-1, 2)


def signed_area(p: np.ndarray) -> float:
    x, y = p[:, 0], p[:, 1]
    return 0.5 * float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1)))


def ensure_ccw(p: np.ndarray) -> np.ndarray:
    """CCW in a y-up frame (positive signed area)."""
    return p if signed_area(p) >= 0 else p[::-1].copy()


def polyline_length(p: np.ndarray, closed: bool = False) -> float:
    d = np.diff(p, axis=0)
    total = float(np.hypot(d[:, 0], d[:, 1]).sum())
    if closed and len(p) > 1:
        total += float(np.hypot(*(p[0] - p[-1])))
    return total


def resample(p: np.ndarray, n: int, closed: bool) -> np.ndarray:
    pts = np.vstack([p, p[:1]]) if closed else p
    seg = np.hypot(*np.diff(pts, axis=0).T)
    s = np.concatenate([[0], np.cumsum(seg)])
    if s[-1] == 0:
        return np.repeat(p[:1], n, axis=0)
    t = np.linspace(0, s[-1], n, endpoint=not closed)
    return np.column_stack([np.interp(t, s, pts[:, 0]), np.interp(t, s, pts[:, 1])])


def smooth_closed(p: np.ndarray, sigma: float) -> np.ndarray:
    if sigma <= 0:
        return p
    return np.column_stack(
        [
            gaussian_filter1d(p[:, 0], sigma, mode="wrap"),
            gaussian_filter1d(p[:, 1], sigma, mode="wrap"),
        ]
    )


def turning_angles(p: np.ndarray, window: int) -> np.ndarray:
    """Turning angle (deg) at each vertex of a closed polyline, measured over +-window points."""
    n = len(p)
    idx = np.arange(n)
    a = p[(idx - window) % n]
    b = p
    c = p[(idx + window) % n]
    v1 = b - a
    v2 = c - b
    ang1 = np.arctan2(v1[:, 1], v1[:, 0])
    ang2 = np.arctan2(v2[:, 1], v2[:, 0])
    d = np.degrees(np.abs((ang2 - ang1 + np.pi) % (2 * np.pi) - np.pi))
    return d


def detect_corners(p: np.ndarray, angle_deg: float, window: int) -> list[int]:
    ang = turning_angles(p, window)
    corners = []
    n = len(p)
    for i in np.argsort(-ang):
        if ang[i] < angle_deg:
            break
        if all(min(abs(i - j), n - abs(i - j)) > 2 * window for j in corners):
            corners.append(int(i))
    return sorted(corners)


def fit_closed_curve(
    p: np.ndarray, n_out: int = 400, corner_angle: float = 50.0, smooth_frac: float = 0.002
) -> tuple[np.ndarray, list[int]]:
    """Douglas-Peucker-free smooth fit of a closed contour.

    1) resample uniformly, 2) light Gaussian smoothing, 3) detect corners, 4) fit a periodic
    cubic B-spline (or piecewise open splines between corners, so corners stay sharp),
    5) resample to n_out points. Returns (points, corner_indices_in_output).
    """
    p = as_xy(p)
    per = polyline_length(p, closed=True)
    n_work = int(np.clip(per / 2.0, 200, 3000))
    q = resample(p, n_work, closed=True)
    step = per / n_work
    sigma = max(0.0, smooth_frac * per / step)
    window = max(3, int(round(0.012 * n_work)))
    corners = detect_corners(q, corner_angle, window)
    if not corners:
        qs = smooth_closed(q, sigma)
        tck, _ = splprep([qs[:, 0], qs[:, 1]], s=len(qs) * (0.15 * step) ** 2, per=1, k=3)
        u = np.linspace(0, 1, n_out, endpoint=False)
        x, y = splev(u, tck)
        return np.column_stack([x, y]), []
    # piecewise: rotate so a corner is first, then fit open splines corner->corner
    q = np.roll(q, -corners[0], axis=0)
    cs = [(c - corners[0]) % n_work for c in corners] + [n_work]
    out, out_corners = [], []
    for a, b in zip(cs[:-1], cs[1:], strict=True):
        seg = np.vstack([q[a:b], q[b % n_work][None]])
        frac = (b - a) / n_work
        m = max(4, int(round(n_out * frac)))
        out_corners.append(sum(len(o) for o in out))
        if len(seg) >= 6:
            segs = seg.copy()
            segs[1:-1] = np.column_stack(
                [
                    gaussian_filter1d(seg[:, 0], sigma, mode="nearest"),
                    gaussian_filter1d(seg[:, 1], sigma, mode="nearest"),
                ]
            )[1:-1]
            k = 3 if len(segs) > 4 else 1
            tck, _ = splprep([segs[:, 0], segs[:, 1]], s=len(segs) * (0.15 * step) ** 2, k=k)
            x, y = splev(np.linspace(0, 1, m, endpoint=False), tck)
            out.append(np.column_stack([x, y]))
        else:
            out.append(resample(seg, m + 1, closed=False)[:-1])
    return np.vstack(out), out_corners


def simplify(p: np.ndarray, eps: float, closed: bool) -> np.ndarray:
    return as_xy(cv2.approxPolyDP(as_xy(p).astype(np.float32).reshape(-1, 1, 2), eps, closed))


# --------------------------------------------------------------------------- frames


@dataclass
class Frame2D:
    """Rigid frame in source units: t along `ax` from `t0`, n along `an` (sign included)."""

    origin: np.ndarray  # a point on the axis (centroid)
    ax: np.ndarray  # unit vector, heel->toe (or along the view's long axis)
    an: np.ndarray  # unit vector perpendicular, already sign-corrected (+lateral / +up)
    t0: float = 0.0  # projection of the heel back point (subtracted so heel X = 0)
    n0: float = 0.0

    def to_frame(self, pts: np.ndarray) -> np.ndarray:
        d = as_xy(pts) - self.origin
        return np.column_stack([d @ self.ax - self.t0, d @ self.an - self.n0])

    def affine(self, scale: float) -> tuple[float, float, float, float, float, float]:
        """(a, b, c, d, e, f) so that out = scale * to_frame(p)."""
        a, b = self.ax * scale
        d, e = self.an * scale
        c = -scale * (float(self.origin @ self.ax) + self.t0)
        f = -scale * (float(self.origin @ self.an) + self.n0)
        return float(a), float(b), float(c), float(d), float(e), float(f)


def principal_axis(pts: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Centroid and unit long-axis direction of a point cloud (e.g. polygon vertices)."""
    p = as_xy(pts)
    c = p.mean(axis=0)
    cov = np.cov((p - c).T)
    w, v = np.linalg.eigh(cov)
    ax = v[:, int(np.argmax(w))]
    return c, ax / np.linalg.norm(ax)


def polygon_principal_axis(poly: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Area-weighted centroid and long axis via image moments of the polygon."""
    p = as_xy(poly).astype(np.float32)
    m = cv2.moments(p.reshape(-1, 1, 2))
    if abs(m["m00"]) < 1e-9:
        return principal_axis(p)
    cx, cy = m["m10"] / m["m00"], m["m01"] / m["m00"]
    mu20, mu02, mu11 = m["mu20"] / m["m00"], m["mu02"] / m["m00"], m["mu11"] / m["m00"]
    theta = 0.5 * math.atan2(2 * mu11, mu20 - mu02)
    return np.array([cx, cy]), np.array([math.cos(theta), math.sin(theta)])


def width_profile(poly_tn: np.ndarray, stations: np.ndarray) -> np.ndarray:
    """For a closed polygon in (t, n) coords, min/max n along each line t = station.

    Returns array (len(stations), 2) with NaN where the line misses the polygon.
    """
    p = as_xy(poly_tn)
    q = np.roll(p, -1, axis=0)
    out = np.full((len(stations), 2), np.nan)
    t1, t2 = p[:, 0], q[:, 0]
    for i, s in enumerate(stations):
        m = ((t1 <= s) & (t2 > s)) | ((t2 <= s) & (t1 > s))
        if not m.any():
            continue
        r = (s - t1[m]) / (t2[m] - t1[m])
        n = p[m, 1] + r * (q[m, 1] - p[m, 1])
        out[i] = (n.min(), n.max())
    return out


# --------------------------------------------------------------------------- chaining


def chain_polylines(
    pieces: list[np.ndarray], tol: float, smooth_cos: float = 0.9
) -> list[tuple[np.ndarray, bool]]:
    """Join open polylines whose endpoints coincide (within tol).

    Returns [(points, closed)]. Pieces already closed are returned as-is.
    At degree-2 nodes chains always continue; at junctions (3+ pieces) they continue only
    into the piece that turns least, and only if it turns by less than acos(smooth_cos).
    """
    out: list[tuple[np.ndarray, bool]] = []
    opens: list[np.ndarray] = []
    for p in pieces:
        p = as_xy(p)
        if len(p) < 2:
            continue
        if len(p) >= 3 and np.hypot(*(p[0] - p[-1])) <= tol:
            out.append((p[:-1] if np.allclose(p[0], p[-1]) else p, True))
        else:
            opens.append(p)
    if not opens:
        return out
    ends = np.array([[*p[0], *p[-1]] for p in opens])  # (k, 4)
    pts = np.vstack([ends[:, :2], ends[:, 2:]])  # endpoint i -> piece i % k, end i // k
    k = len(opens)
    # cluster endpoints by snapping to a grid of size tol, then by union-find on neighbours
    from scipy.spatial import cKDTree

    tree = cKDTree(pts)
    parent = list(range(len(pts)))

    def find(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    for a, b in tree.query_pairs(tol):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb
    node = [find(i) for i in range(len(pts))]
    from collections import defaultdict

    incident: dict[int, list[int]] = defaultdict(list)  # node -> endpoint indices
    for i, nd in enumerate(node):
        incident[nd].append(i)
    used = [False] * k

    def other_end(ep: int) -> int:
        return ep + k if ep < k else ep - k

    for start in range(k):
        if used[start]:
            continue
        # walk backwards to a chain start (a node that is not degree-2), or detect a loop
        cur_ep = start  # entering piece `start` at its start endpoint
        seen = {start}
        while True:
            nd = node[cur_ep]
            inc = [e for e in incident[nd] if e % k != cur_ep % k]
            if len(incident[nd]) != 2 or not inc:
                break
            nxt = inc[0]
            piece = nxt % k
            if piece in seen:
                break
            seen.add(piece)
            cur_ep = other_end(nxt)
        # now walk forwards from cur_ep
        chain: list[np.ndarray] = []
        ep = cur_ep
        closed = False
        while True:
            piece = ep % k
            if used[piece]:
                closed = chain != [] and piece == cur_ep % k
                break
            used[piece] = True
            p = opens[piece] if ep < k else opens[piece][::-1]
            chain.append(p if not chain else p[1:])
            exit_ep = other_end(ep)
            nd = node[exit_ep]
            inc = [e for e in incident[nd] if e != exit_ep]
            if not inc:
                break
            if len(incident[nd]) == 2:
                ep = inc[0]
                continue
            # junction (other strokes meet here): continue along the smoothest direction,
            # so an outline survives tread lines ending on it
            d_in = p[-1] - p[-2]
            best_e, best_cos = None, smooth_cos
            for e in inc:
                q = opens[e % k] if e < k else opens[e % k][::-1]
                if len(q) < 2:
                    continue
                d_out = q[1] - q[0]
                c = float(d_in @ d_out) / (np.linalg.norm(d_in) * np.linalg.norm(d_out) + 1e-12)
                if c > best_cos and (not used[e % k] or e % k == cur_ep % k):
                    best_e, best_cos = e, c
            if best_e is None:
                break
            ep = best_e
        pts_chain = np.vstack(chain)
        if not closed and len(pts_chain) >= 3 and np.hypot(*(pts_chain[0] - pts_chain[-1])) <= tol:
            closed = True
        if closed and np.hypot(*(pts_chain[0] - pts_chain[-1])) <= tol:
            pts_chain = pts_chain[:-1]
        out.append((pts_chain, closed))
    return out


def dedupe_polylines(
    items: list[tuple[np.ndarray, bool]], tol: float
) -> list[tuple[np.ndarray, bool]]:
    """Drop polylines that duplicate an earlier one (same closedness, near-identical geometry)."""
    kept: list[tuple[np.ndarray, bool]] = []
    sigs: list[tuple[np.ndarray, np.ndarray, float]] = []
    for p, closed in items:
        bb = np.concatenate([p.min(axis=0), p.max(axis=0)])
        length = polyline_length(p, closed)
        dup = False
        for (kp, kc), (kbb, _, klen) in zip(kept, sigs, strict=True):
            if (
                kc != closed
                or np.abs(kbb - bb).max() > tol
                or abs(klen - length) > max(tol, 0.01 * length)
            ):
                continue
            from scipy.spatial import cKDTree

            d1, _ = cKDTree(kp).query(resample(p, 40, closed))
            if d1.max() <= tol * 2:
                dup = True
                break
        if not dup:
            kept.append((p, closed))
            sigs.append((bb, None, length))
    return kept


def point_in_poly(poly: np.ndarray, pt) -> bool:
    return (
        cv2.pointPolygonTest(
            as_xy(poly).astype(np.float32).reshape(-1, 1, 2), (float(pt[0]), float(pt[1])), False
        )
        >= 0
    )
