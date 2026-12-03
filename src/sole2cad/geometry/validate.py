"""Solid validation: BRepCheck validity, closedness (no free edges), volume, bbox, and wall
thickness sampled by vertical rays at the build stations."""

from __future__ import annotations

import numpy as np
from OCP.gp import gp_Dir, gp_Lin, gp_Pnt
from OCP.IntCurvesFace import IntCurvesFace_ShapeIntersector
from OCP.ShapeAnalysis import ShapeAnalysis_FreeBounds
from OCP.TopAbs import TopAbs_EDGE
from OCP.TopExp import TopExp_Explorer


def _count_edges(shape) -> int:
    n = 0
    exp = TopExp_Explorer(shape, TopAbs_EDGE)
    while exp.More():
        n += 1
        exp.Next()
    return n


def free_edge_count(shape) -> int:
    fb = ShapeAnalysis_FreeBounds(shape.wrapped, 1e-3, False, False)
    return _count_edges(fb.GetClosedWires()) + _count_edges(fb.GetOpenWires())


def ray_thickness(shape, xs, ys) -> list[dict]:
    """Material segments along vertical lines at (x, y). Returns per-station min/max."""
    si = IntCurvesFace_ShapeIntersector()
    si.Load(shape.wrapped, 1e-4)
    out = []
    for x, y in zip(xs, ys, strict=True):
        si.Perform(gp_Lin(gp_Pnt(float(x), float(y), -500.0), gp_Dir(0, 0, 1)), 0.0, 2000.0)
        ws = sorted(si.WParameter(i) for i in range(1, si.NbPnt() + 1))
        # merge near-duplicate hits (ray through an edge)
        merged: list[float] = []
        for w in ws:
            if not merged or w - merged[-1] > 1e-4:
                merged.append(w)
        segs = [b - a for a, b in zip(merged[0::2], merged[1::2], strict=False)]
        if segs:
            out.append(
                {"x": float(x), "y": float(y), "min": float(min(segs)), "max": float(max(segs))}
            )
    return out


def validate_solid(shape, stations_x=None, outline_width_fn=None) -> dict:
    if shape is None:
        return {"ok": False, "reason": "no solid"}
    bb = shape.BoundingBox()
    res = {
        "valid": bool(shape.isValid()),
        "n_solids": len(shape.Solids()),
        "free_edges": free_edge_count(shape),
        "volume_mm3": float(shape.Volume()),
        "bbox": {
            "xmin": bb.xmin,
            "ymin": bb.ymin,
            "zmin": bb.zmin,
            "xmax": bb.xmax,
            "ymax": bb.ymax,
            "zmax": bb.zmax,
        },
    }
    res["closed"] = res["free_edges"] == 0
    if stations_x is not None:
        xs, ys = [], []
        for x in stations_x[1:-1]:
            ylo, yhi = outline_width_fn(x) if outline_width_fn else (-1.0, 1.0)
            for f in (0.25, 0.5, 0.75):
                xs.append(x)
                ys.append(ylo + f * (yhi - ylo))
        samples = ray_thickness(shape, xs, ys)
        mins = [s["min"] for s in samples]
        res["wall_samples"] = len(samples)
        res["min_wall_mm"] = float(min(mins)) if mins else None
        res["median_wall_mm"] = float(np.median(mins)) if mins else None
    res["ok"] = res["valid"] and res["closed"] and res["volume_mm3"] > 0 and res["n_solids"] >= 1
    return res
