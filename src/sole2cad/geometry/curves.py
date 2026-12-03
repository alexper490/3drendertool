"""Clean closed curves: polygon repair, orientation, NURBS (OCC B-splines) and wires.

One B-spline representation is produced here and reused everywhere, so the STEP solid, the
.3dm curves and the DXF splines are the same curves.
"""

from __future__ import annotations

from dataclasses import dataclass

import cadquery as cq
import cv2
import numpy as np
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakePolygon
from OCP.GeomAPI import GeomAPI_Interpolate
from OCP.gp import gp_Pnt
from OCP.TColgp import TColgp_HArray1OfPnt

from ..extract.geom import polyline_length, resample, signed_area

# --------------------------------------------------------------------------- polygons


def drop_tiny_segments(p: np.ndarray, min_len: float = 0.05) -> np.ndarray:
    keep = [0]
    for i in range(1, len(p)):
        if np.hypot(*(p[i] - p[keep[-1]])) >= min_len:
            keep.append(i)
    q = p[keep]
    if len(q) > 3 and np.hypot(*(q[0] - q[-1])) < min_len:
        q = q[:-1]
    return q


def _segments_intersect(a, b, c, d) -> bool:
    def orient(p, q, r):
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])

    o1, o2, o3, o4 = orient(a, b, c), orient(a, b, d), orient(c, d, a), orient(c, d, b)
    return (o1 * o2 < 0) and (o3 * o4 < 0)


def self_intersects(p: np.ndarray) -> bool:
    n = len(p)
    if n < 4:
        return False
    segs = [(p[i], p[(i + 1) % n]) for i in range(n)]
    mins = np.array([np.minimum(a, b) for a, b in segs])
    maxs = np.array([np.maximum(a, b) for a, b in segs])
    for i in range(n):
        cand = np.nonzero(
            (mins[:, 0] <= maxs[i, 0])
            & (maxs[:, 0] >= mins[i, 0])
            & (mins[:, 1] <= maxs[i, 1])
            & (maxs[:, 1] >= mins[i, 1])
        )[0]
        for j in cand:
            if j <= i + 1 or (i == 0 and j == n - 1):
                continue
            if _segments_intersect(*segs[i], *segs[j]):
                return True
    return False


def repair_polygon(p: np.ndarray, res: float = 0.05) -> np.ndarray | None:
    """Make a simple polygon from a self-intersecting one by rasterising at `res` mm and
    re-tracing the outer contour. Returns None if nothing usable remains."""
    lo = p.min(axis=0) - 2 * res
    pix = np.round((p - lo) / res).astype(np.int32)
    w, h = pix.max(axis=0) + 3
    if w * h > 4e7:
        return None
    m = np.zeros((h, w), np.uint8)
    cv2.fillPoly(m, [pix.reshape(-1, 1, 2)], 1)
    cnts, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not cnts:
        return None
    c = max(cnts, key=cv2.contourArea).reshape(-1, 2).astype(np.float64) * res + lo
    c = (
        cv2.approxPolyDP(c.astype(np.float32).reshape(-1, 1, 2), res, True)
        .reshape(-1, 2)
        .astype(np.float64)
    )
    return c if len(c) >= 3 and abs(signed_area(c)) > 0 else None


def clean_polygon(
    p, *, ccw: bool = True, min_seg: float = 0.05
) -> tuple[np.ndarray | None, list[str]]:
    """Drop tiny segments, repair self-intersections, set orientation (CCW outer / CW hole)."""
    notes: list[str] = []
    p = np.asarray(p, dtype=np.float64).reshape(-1, 2)
    if len(p) >= 2 and np.allclose(p[0], p[-1]):
        p = p[:-1]
    p = drop_tiny_segments(p, min_seg)
    if len(p) < 3 or abs(signed_area(p)) < 1e-6:
        return None, ["degenerate polygon"]
    if self_intersects(p):
        r = repair_polygon(p)
        if r is None:
            return None, ["self-intersecting and could not be repaired"]
        notes.append("self-intersection repaired by re-tracing")
        p = r
    if (signed_area(p) > 0) != ccw:
        p = p[::-1].copy()
    return p, notes


# --------------------------------------------------------------------------- NURBS


@dataclass
class Nurbs:
    """Non-rational B-spline in OpenNURBS-friendly form."""

    degree: int
    poles: np.ndarray  # (n, 3)
    knots: np.ndarray  # full knot vector, length n + degree + 1
    closed: bool

    @property
    def rhino_knots(self) -> np.ndarray:  # OpenNURBS drops the first and last knot
        return self.knots[1:-1]


def _to_nurbs(curve, closed: bool) -> Nurbs:
    c = curve
    if c.IsPeriodic():
        c = c.Copy()
        c.SetNotPeriodic()
    n = c.NbPoles()
    poles = np.array([[c.Pole(i).X(), c.Pole(i).Y(), c.Pole(i).Z()] for i in range(1, n + 1)])
    knots = []
    for i in range(1, c.NbKnots() + 1):
        knots += [c.Knot(i)] * c.Multiplicity(i)
    return Nurbs(c.Degree(), poles, np.array(knots), closed)


def interpolate(points3: np.ndarray, periodic: bool):
    arr = TColgp_HArray1OfPnt(1, len(points3))
    for i, q in enumerate(points3, 1):
        arr.SetValue(i, gp_Pnt(float(q[0]), float(q[1]), float(q[2])))
    it = GeomAPI_Interpolate(arr, periodic, 1e-7)
    it.Perform()
    if not it.IsDone():
        raise RuntimeError("B-spline interpolation failed")
    return it.Curve()


@dataclass
class ClosedCurve:
    """A closed planar curve as one periodic B-spline, or B-spline pieces joined at kinks."""

    segments: list  # Geom_BSplineCurve handles
    nurbs: list[Nurbs]
    points: np.ndarray  # the (resampled) points it interpolates, z included

    def wire(self) -> cq.Wire:
        edges = [cq.Edge(BRepBuilderAPI_MakeEdge(s).Edge()) for s in self.segments]
        return cq.Wire.assembleEdges(edges)

    def sample(self, n: int = 400) -> np.ndarray:
        return _sample_wire(self.wire(), n)


def _sample_wire(w: cq.Wire, n: int) -> np.ndarray:
    pts = [w.positionAt(t) for t in np.linspace(0, 1, n, endpoint=False)]
    return np.array([[p.x, p.y] for p in pts])


def closed_nurbs(points_xy, corner_indices=(), z: float = 0.0, n_target: int = 160) -> ClosedCurve:
    """Degree-3 interpolating curve through a closed polygon: periodic if there are no corners,
    otherwise one open B-spline per corner-to-corner piece (kinks kept sharp)."""
    p = np.asarray(points_xy, dtype=np.float64).reshape(-1, 2)
    n0 = len(p)
    corners = sorted({int(c) % n0 for c in corner_indices})
    if not corners:
        q = resample(p, n_target, closed=True)
        q3 = np.column_stack([q, np.full(len(q), z)])
        crv = interpolate(q3, periodic=True)
        return ClosedCurve([crv], [_to_nurbs(crv, True)], q3)
    p = np.roll(p, -corners[0], axis=0)
    cs = [(c - corners[0]) % n0 for c in corners] + [n0]
    per = polyline_length(p, closed=True)
    segs, nurbs, allpts = [], [], []
    for a, b in zip(cs[:-1], cs[1:], strict=True):
        piece = np.vstack([p[a:b], p[b % n0][None]])
        m = max(4, int(round(n_target * polyline_length(piece) / per)))
        q = resample(piece, m, closed=False)
        q3 = np.column_stack([q, np.full(len(q), z)])
        crv = interpolate(q3, periodic=False)
        segs.append(crv)
        nurbs.append(_to_nurbs(crv, False))
        allpts.append(q3[:-1])
    return ClosedCurve(segs, nurbs, np.vstack(allpts))


def polygon_wire(points_xy, z: float = 0.0) -> cq.Wire:
    mk = BRepBuilderAPI_MakePolygon()
    for x, y in np.asarray(points_xy).reshape(-1, 2):
        mk.Add(gp_Pnt(float(x), float(y), float(z)))
    mk.Close()
    return cq.Wire(mk.Wire())


def polygon_nurbs(points_xy, z: float = 0.0) -> Nurbs:
    """A closed polyline as a degree-1 NURBS (for DXF / 3dm parity)."""
    p = np.asarray(points_xy, dtype=np.float64).reshape(-1, 2)
    p = np.vstack([p, p[:1]])
    n = len(p)
    poles = np.column_stack([p, np.full(n, z)])
    knots = np.concatenate([[0.0], np.arange(n, dtype=float), [n - 1.0]])
    return Nurbs(1, poles, knots, True)
