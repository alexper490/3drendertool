"""Outsole solid from a spec (OpenCascade via CadQuery).

Method ("band intersection"), chosen over lofting transverse sections because it is exact
in plan and in side view and uses only simple, robust booleans:

  slab  = outline prism (outline extruded vertically)
          ∩ rocker band (XZ region between z_u(x) and z_u(x)+base, extruded across Y)
  lug_i = lug prism ∩ outline-inset prism ∩ band(z_u(x)-depth_i, z_u(x))
  outsole = slab (− recesses − logo pad) ∪ sidewall ring ∪ lugs

with z_g(x) the rocker (ground contact), z_u = z_g + lug_depth the base underside. Loft
sections cannot represent the toe/heel tips (width → 0) without degenerate sections; the band
method has no such case. The same method is used in the Rhino build script.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import cadquery as cq
import numpy as np
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge
from OCP.BRepLib import BRepLib

from ..extract.geom import width_profile
from ..spec import Spec
from .curves import ClosedCurve, clean_polygon, closed_nurbs, interpolate, polygon_wire
from .params import BuildParams
from .rocker import Rocker, build_rocker
from .validate import validate_solid


@dataclass
class LugResult:
    id: str
    status: str  # ok | skipped | failed
    reason: str = ""
    depth: float = 0.0
    volume: float = 0.0
    zone: str | None = None


@dataclass
class BuildResult:
    outsole: cq.Shape | None
    slab: cq.Shape | None
    zone_bodies: list[tuple[str, cq.Shape]]
    outline: ClosedCurve
    rocker: Rocker
    params: BuildParams
    lugs: list[LugResult]
    lug_polys: list[tuple[str, np.ndarray, float]]  # (id, cleaned polygon, depth) actually used
    recess_polys: list[tuple[str, np.ndarray, float]]
    logo_poly: np.ndarray | None
    method: str
    log: list[str] = field(default_factory=list)
    validation: dict = field(default_factory=dict)
    length: float = 0.0


def _line(a, b) -> cq.Edge:
    return cq.Edge.makeLine(cq.Vector(*a), cq.Vector(*b))


def _bspline_edge(points3) -> cq.Edge:
    return cq.Edge(BRepBuilderAPI_MakeEdge(interpolate(np.asarray(points3), periodic=False)).Edge())


BAND_STATIONS_MIN = 120  # polyline resolution of the rocker band (chord error << 0.05 mm)
OUTLINE_FACETS = 400


def band_solid(
    rocker: Rocker, lo: float, hi: float, x0: float, x1: float, y0: float, y1: float, n: int
) -> cq.Shape:
    """Solid between z = rocker(x)+lo and z = rocker(x)+hi for x in [x0, x1], y in [y0, y1].

    Built from a fine polyline, not a B-spline: OCC booleans between two swept B-spline
    surfaces (this band x the B-spline outline prism) returned volumes off by -60 %..+200 %
    in testing, while the faceted version matches area x thickness to 0.01 %."""
    n = max(n, BAND_STATIONS_MIN)
    xs = rocker.stations(n, x0, x1)
    zr = rocker.z(xs)
    pts = [cq.Vector(x, y1, z + lo) for x, z in zip(xs, zr, strict=True)]
    pts += [cq.Vector(x, y1, z + hi) for x, z in zip(xs[::-1], zr[::-1], strict=True)]
    return _extrude(cq.Wire.makePolygon(pts, close=True), cq.Vector(0, -(y1 - y0), 0))


def _extrude(wire: cq.Wire, vec: cq.Vector) -> cq.Shape:
    """Extrude a planar wire so the result is a correctly oriented solid.

    A face whose normal opposes the extrusion direction yields an inside-out solid, which OCC
    booleans may treat as its complement. Offset wires and XZ profiles can come back in either
    direction, so the face is built from the reversed wire when needed, and the solid is then
    oriented explicitly as a safety net."""
    face = cq.Face.makeFromWires(wire)
    if face.normalAt().dot(vec) < 0:
        face = cq.Face.makeFromWires(cq.Wire(wire.wrapped.Reversed()))
    s = cq.Solid.extrudeLinear(face, vec)
    BRepLib.OrientClosedSolid_s(s.wrapped)
    return s


def prism(wire: cq.Wire, z0: float, z1: float) -> cq.Shape:
    w = wire.translate(cq.Vector(0, 0, z0 - wire.Center().z))
    return _extrude(w, cq.Vector(0, 0, z1 - z0))


def _largest_offset(wire: cq.Wire, d: float, kind: str = "arc") -> cq.Wire | None:
    try:
        ws = wire.offset2D(d, kind)
    except Exception:
        return None
    if not ws:
        return None
    return max(ws, key=lambda w: cq.Face.makeFromWires(w).Area())


def _solid_or_none(shape) -> cq.Shape | None:
    if shape is None:
        return None
    try:
        if not shape.Solids() or shape.Volume() <= 1e-6:
            return None
    except Exception:
        return None
    return shape


def build_outsole(spec: Spec, params: BuildParams) -> BuildResult:
    if spec.outline is None:
        raise ValueError("spec has no outline: run extraction first (or fix the plan view)")
    log: list[str] = []
    pts = np.asarray(spec.outline.points, dtype=np.float64)
    poly, notes = clean_polygon(pts, ccw=True)
    if poly is None:
        raise ValueError(f"outline unusable: {notes}")
    log += [f"outline: {n}" for n in notes]
    corners = spec.outline.corner_indices if len(poly) == len(pts) else []
    outline = closed_nurbs(poly, corners, z=0.0)
    L = float(pts[:, 0].max())
    x0, x1 = float(pts[:, 0].min()) - 2.0, float(pts[:, 0].max()) + 2.0
    y0, y1 = float(pts[:, 1].min()) - 10.0, float(pts[:, 1].max()) + 10.0
    rocker = build_rocker(spec, L, params.toe_spring, params.heel_lift)
    log.append(
        f"rocker: {rocker.source}; toe spring {rocker.toe_spring:.2f} mm, heel lift {rocker.heel_lift:.2f} mm"
    )
    n = max(12, params.stations)
    zmax = (
        float(rocker.zs.max())
        + params.lug_depth
        + params.base_thickness
        + params.wall_height
        + 20.0
    )
    # the OCC solid uses a fine polygon of the B-spline outline (see band_solid); the
    # exported curves and the Rhino build script keep the true NURBS
    facets = outline.sample(OUTLINE_FACETS)
    wire = polygon_wire(facets)
    log.append(
        f"solid: outline as {OUTLINE_FACETS}-facet polygon of the NURBS, rocker band as polyline "
        f"({max(n, BAND_STATIONS_MIN)} stations)"
    )
    out_prism = prism(wire, -20.0, zmax)
    Lu = params.lug_depth  # base underside offset above the rocker
    method = "band intersection (exact outline x rocker)"
    slab = None
    try:
        band = band_solid(rocker, Lu, Lu + params.base_thickness, x0, x1, y0, y1, n)
        slab = _solid_or_none(out_prism.intersect(band))
        if slab is None or not slab.isValid():
            raise RuntimeError("band intersection produced no valid solid")
    except Exception as exc:
        method = "FALLBACK flat extrusion (no rocker)"
        log.append(f"band intersection failed ({exc}); flat extrusion of the outline used")
        slab = prism(wire, Lu, Lu + params.base_thickness)
    base_slab_volume = float(slab.Volume()) if slab is not None else None

    # sidewall ring (optional)
    if params.wall_height > 0 and method.startswith("band"):
        try:
            outer = _largest_offset(wire, params.flare_out) if params.flare_out > 0 else wire
            inner = _largest_offset(wire, -params.wall_thickness)
            ring = prism(outer, -20.0, zmax).cut(prism(inner, -20.0, zmax))
            # overlap the slab by half its thickness: near-coplanar contact faces make OCC
            # booleans fail or return inside-out solids
            wband = band_solid(
                rocker,
                Lu + 0.5 * params.base_thickness,
                Lu + params.base_thickness + params.wall_height,
                x0,
                x1,
                y0 - 10,
                y1 + 10,
                n,
            )
            ring = _solid_or_none(ring.intersect(wband))
            if ring is not None:
                slab = slab.fuse(ring).clean()
                log.append(
                    f"sidewall: height {params.wall_height} mm, thickness {params.wall_thickness} mm, flare {params.flare_out} mm"
                )
        except Exception as exc:
            log.append(f"sidewall failed and was skipped: {exc}")

    # recesses and logo pad: cut into the base underside
    recess_polys: list[tuple[str, np.ndarray, float]] = []
    cut_tools = []
    for r in spec.tread.recesses:
        depth = (
            abs(r.depth.value)
            if r.depth.value
            else (abs(spec.thicknesses.recess_depth.value or 0) or 0.0)
        )
        if depth <= 0:
            continue
        p, _ = clean_polygon(r.polygon, ccw=True)
        if p is None:
            continue
        recess_polys.append((r.id, p, depth))
        cut_tools.append(
            ("recess " + r.id, polygon_wire(p), min(depth, 0.8 * params.base_thickness))
        )
    if spec.tread.recesses == [] and spec.thicknesses.recess_depth.value is not None:
        log.append("recess depth is known but no recess regions are identified: nothing cut")
    logo_poly = None
    if spec.logos and spec.logos[0].polygon:
        lp, _ = clean_polygon(spec.logos[0].polygon, ccw=True)
        if lp is not None:
            logo_poly = lp
            cut_tools.append(("logo", polygon_wire(lp), params.logo_depth))
    for name, w, depth in cut_tools:
        try:
            tool = _solid_or_none(
                prism(w, -20.0, zmax).intersect(
                    band_solid(rocker, Lu - 1.0, Lu + depth, x0, x1, y0, y1, n)
                )
            )
            if tool is not None:
                cut = slab.cut(tool)
                if cut.isValid() and cut.Volume() > 0:
                    slab = cut
                    log.append(f"{name}: recessed {depth:.2f} mm")
        except Exception as exc:
            log.append(f"{name}: cut failed ({exc}), skipped")

    # lugs
    lug_results: list[LugResult] = []
    lug_polys: list[tuple[str, np.ndarray, float]] = []
    lug_solids: list[tuple[str, cq.Shape]] = []
    inset = (
        _largest_offset(wire, -params.edge_margin, "intersection")
        if params.edge_margin > 0
        else wire
    )
    inset_prism = prism(inset, -20.0, zmax) if inset is not None else out_prism
    candidates = list(spec.tread.lugs) + (
        list(spec.tread.regions) if params.regions_as_lugs else []
    )
    bands: dict[float, cq.Shape] = {}
    tan_d = math.tan(math.radians(params.draft_deg))
    for lug in candidates:
        depth = params.shank_lug_depth if lug.zone == "midfoot" else params.lug_depth
        depth = min(depth, Lu)
        res = LugResult(lug.id, "skipped", depth=depth, zone=lug.zone)
        lug_results.append(res)
        p, notes = clean_polygon(lug.polygon, ccw=True)
        if p is None:
            res.reason = "; ".join(notes)
            continue
        if notes:
            res.reason = "; ".join(notes)
        try:
            xs_l = p[:, 0]
            zr = rocker.z(np.linspace(xs_l.min(), xs_l.max(), 8))
            zb, zt = float(zr.min()) + Lu - depth - 1.0, float(zr.max()) + Lu + 1.0
            if tan_d > 0:
                w_top = _largest_offset(polygon_wire(p), 1.0 * tan_d, "intersection")
                w_bot = _largest_offset(polygon_wire(p), -(zt - zb - 1.0) * tan_d, "intersection")
                if w_top is None or w_bot is None:
                    tool = prism(polygon_wire(p), zb, zt)
                    res.reason = (
                        res.reason + "; " if res.reason else ""
                    ) + "too small for draft: drawn straight"
                else:
                    tool = cq.Solid.makeLoft(
                        [
                            w_bot.translate(cq.Vector(0, 0, zb - w_bot.Center().z)),
                            w_top.translate(cq.Vector(0, 0, zt - w_top.Center().z)),
                        ],
                        True,
                    )
            else:
                tool = prism(polygon_wire(p), zb, zt)
            key = round(depth, 3)
            if key not in bands:
                # reach half a base thickness into the slab (robust union, no coplanar contact)
                bands[key] = _solid_or_none(
                    inset_prism.intersect(
                        band_solid(
                            rocker, Lu - depth, Lu + 0.5 * params.base_thickness, x0, x1, y0, y1, n
                        )
                    )
                )
            s = _solid_or_none(tool.intersect(bands[key])) if bands[key] is not None else None
            if s is None:
                res.reason = (res.reason + "; " if res.reason else "") + "outside the inset outline"
                continue
            if not s.isValid():
                res.status, res.reason = "failed", "invalid lug solid"
                continue
            res.volume = float(s.Volume())
            lug_solids.append((lug.id, s))
            lug_polys.append((lug.id, p, depth))
        except Exception as exc:
            res.status, res.reason = "failed", f"{exc.__class__.__name__}: {exc}"
    outsole = slab
    if lug_solids:
        try:
            fused = slab.fuse(*[s for _, s in lug_solids])
            if not fused.isValid():
                raise RuntimeError("batched union not valid")
            outsole = fused
            for r in lug_results:
                if any(r.id == i for i, _ in lug_solids):
                    r.status = "ok"
        except Exception as exc:
            log.append(f"batched lug union failed ({exc}); fusing lugs one by one")
            outsole = slab
            for lid, s in lug_solids:
                r = next(x for x in lug_results if x.id == lid)
                try:
                    f = outsole.fuse(s)
                    if f.isValid():
                        outsole, r.status = f, "ok"
                    else:
                        r.status, r.reason = "failed", "union produced invalid solid"
                except Exception as e2:
                    r.status, r.reason = "failed", f"union: {e2}"
    try:
        outsole = outsole.clean()
    except Exception:
        pass
    ok = sum(r.status == "ok" for r in lug_results)
    log.append(
        f"lugs: {ok} added, {sum(r.status == 'skipped' for r in lug_results)} skipped, {sum(r.status == 'failed' for r in lug_results)} failed"
    )

    # material zone bodies (portion of the base slab inside each zone polygon)
    zone_bodies = []
    for z in spec.material_zones:
        if len(z.polygon) < 3:
            continue
        p, _ = clean_polygon(z.polygon, ccw=True)
        if p is None:
            continue
        try:
            b = _solid_or_none(slab.intersect(prism(polygon_wire(p), -20.0, zmax)))
            if b is not None:
                zone_bodies.append((f"{z.material}_{z.id}", b))
        except Exception as exc:
            log.append(f"zone {z.id}: body failed ({exc}); kept as curves only")

    def width_at(x):
        wp = width_profile(poly, np.array([x]))[0]
        return (float(wp[0]), float(wp[1])) if not np.isnan(wp[0]) else (0.0, 0.0)

    stations = rocker.stations(n, float(pts[:, 0].min()) + 1.0, float(pts[:, 0].max()) - 1.0)
    validation = validate_solid(outsole, stations, width_at)
    validation["slab_volume_mm3"] = float(slab.Volume())
    # analytic self-check: the band has constant vertical thickness, so before recesses /
    # sidewall the slab volume is exactly outline area x base thickness
    area = abs(cq.Face.makeFromWires(wire).Area())
    validation["outline_area_mm2"] = area
    validation["slab_vs_area_x_base"] = (
        float(base_slab_volume / (area * params.base_thickness)) if base_slab_volume else None
    )
    return BuildResult(
        outsole,
        slab,
        zone_bodies,
        outline,
        rocker,
        params,
        lug_results,
        lug_polys,
        recess_polys,
        logo_poly,
        method,
        log,
        validation,
        L,
    )
