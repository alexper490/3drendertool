#! python3
"""sole2cad - rebuild the outsole natively in Rhino 8 / 9 (RhinoCommon, Python 3).

Reads spec.json and build_params.json from the folder this script is in and builds editable
NURBS geometry: outline curve, rocker band, base slab, lugs, logo recess, optional sidewall.

HOW TO RUN
  Rhino: Tools > Script Editor > File > Open this file > Run (green triangle)
  or type:  _-RunPythonScript "C:\\path\\to\\build_in_rhino.py"
Edit the PARAMETERS block below and run again. Each run deletes and replaces the objects on
the "sole2cad::Rhino Build" layers, so your own layers are never touched.
"""

# ============================ PARAMETERS (edit, then re-run) ============================
BASE_THICKNESS = None  # mm - base plate thickness.            None = value from the spec
LUG_DEPTH = None  # mm - lug height below the base.       None = value from the spec
SHANK_LUG_DEPTH = None  # mm - lugs in the midfoot zone.        None = value from the spec
DRAFT_DEG = None  # degrees - lug wall draft (0 = straight). None = value from the build
TOE_SPRING = None  # mm - toe tip height above ground.     None = from the side profile
HEEL_LIFT = None  # mm - heel height above ground.        None = from the side profile
EDGE_MARGIN = None  # mm - lugs stay this far inside the outline. None = from the build
LOGO_DEPTH = None  # mm - logo pad recess.                 None = from the build
WALL_HEIGHT = None  # mm - sidewall above the base (0 = none). None = from the build
INCLUDE_REGIONS = False  # also build single-loop "regions" as lugs
SMOOTH = True  # True: NURBS rocker band; False: faceted band (more robust booleans)
ADD_PICTURE_FRAME = True  # trace-over picture of the source drawing at true scale
# ========================================================================================

import json
import math
import os
import time

import Rhino
import Rhino.Geometry as rg
import scriptcontext as sc

ROOT_LAYER = "sole2cad::Rhino Build"


def _here():
    try:
        return os.path.dirname(os.path.abspath(__file__))
    except NameError:  # pasted into the editor without saving
        return os.getcwd()


def _load():
    spec_path = os.environ.get("SOLE2CAD_SPEC") or os.path.join(_here(), "spec.json")
    folder = os.path.dirname(spec_path)
    with open(spec_path, encoding="utf-8") as fh:
        spec = json.load(fh)
    with open(os.path.join(folder, "build_params.json"), encoding="utf-8") as fh:
        bp = json.load(fh)
    return spec, bp, folder


def _pick(user, value):
    return value if user is None else float(user)


# ----------------------------------------------------------------------------- geometry


def _stations(n, x0, x1):
    return [x0 + (x1 - x0) * (1 - math.cos(math.pi * i / (n - 1))) / 2 for i in range(n)]


def _interp(xs, ys, x):
    if x <= xs[0]:
        return ys[0]
    if x >= xs[-1]:
        return ys[-1]
    lo, hi = 0, len(xs) - 1
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if xs[mid] <= x:
            lo = mid
        else:
            hi = mid
    t = (x - xs[lo]) / (xs[hi] - xs[lo])
    return ys[lo] + t * (ys[hi] - ys[lo])


class Rocker:
    def __init__(self, xs, zs, apex_x, heel_x, toe_spring=None, heel_lift=None):
        self.xs, self.zs = list(xs), list(zs)
        if toe_spring is not None and self.zs[-1] > 1e-6:
            k = toe_spring / self.zs[-1]
            self.zs = [z * k if x > apex_x else z for x, z in zip(self.xs, self.zs)]
        if heel_lift is not None and self.zs[0] > 1e-6:
            k = heel_lift / self.zs[0]
            self.zs = [z * k if x < heel_x else z for x, z in zip(self.xs, self.zs)]

    def z(self, x):
        return _interp(self.xs, self.zs, x)


def _orient(b):
    if b is not None and b.SolidOrientation == rg.BrepSolidOrientation.Inward:
        b.Flip()
    return b


def _extrude_planar(curve, vec, tol):
    """Closed planar curve swept along vec (vec must be normal to the curve's plane), capped,
    outward-oriented. Extrusion.Create sweeps along the curve plane's normal, whose sign
    depends on the curve direction, so the result is moved into the intended span."""
    b = None
    ext = rg.Extrusion.Create(curve, vec.Length, True)
    if ext is not None:
        b = ext.ToBrep(True)
    if b is None:  # fallback: generic sweep + planar caps
        srf = rg.Surface.CreateExtrusion(curve, vec)
        b = srf.ToBrep().CapPlanarHoles(tol) if srf is not None else None
    if b is None:
        return None
    cb, bb = curve.GetBoundingBox(True), b.GetBoundingBox(True)
    want = [
        min(cb.Min.X, cb.Min.X + vec.X),
        min(cb.Min.Y, cb.Min.Y + vec.Y),
        min(cb.Min.Z, cb.Min.Z + vec.Z),
    ]
    b.Translate(rg.Vector3d(want[0] - bb.Min.X, want[1] - bb.Min.Y, want[2] - bb.Min.Z))
    return _orient(b)


def _closed_xz_curve(xs, z_lo, z_hi, y, smooth):
    bot = [rg.Point3d(x, y, z) for x, z in zip(xs, z_lo)]
    top = [rg.Point3d(x, y, z) for x, z in zip(reversed(xs), reversed(z_hi))]
    if smooth:
        parts = [
            rg.Curve.CreateInterpolatedCurve(bot, 3),
            rg.LineCurve(bot[-1], top[0]),
            rg.Curve.CreateInterpolatedCurve(top, 3),
            rg.LineCurve(top[-1], bot[0]),
        ]
        joined = rg.Curve.JoinCurves(parts, 0.001)
        return joined[0] if joined else None
    return rg.PolylineCurve(bot + top + [bot[0]])


def band(rocker, lo, hi, box, tol, smooth, n=120):
    x0, x1, y0, y1 = box
    xs = _stations(n, x0, x1)
    zr = [rocker.z(x) for x in xs]
    crv = _closed_xz_curve(xs, [z + lo for z in zr], [z + hi for z in zr], y1, smooth)
    return _extrude_planar(crv, rg.Vector3d(0, -(y1 - y0), 0), tol)


def prism(curve, z0, z1, tol):
    c = curve.DuplicateCurve()
    bb = c.GetBoundingBox(True)
    c.Translate(rg.Vector3d(0, 0, z0 - bb.Min.Z))
    return _extrude_planar(c, rg.Vector3d(0, 0, z1 - z0), tol)


def make_outline(pieces):
    """Degree-3 interpolated NURBS through the outline points: periodic when there is one piece,
    otherwise open pieces joined at the kinks. Always returned closed."""
    if len(pieces) == 1:
        pts = [rg.Point3d(x, y, 0) for x, y in pieces[0]]
        crv = rg.Curve.CreateInterpolatedCurve(pts + [pts[0]], 3, rg.CurveKnotStyle.ChordPeriodic)
    else:
        segs = [
            rg.Curve.CreateInterpolatedCurve([rg.Point3d(x, y, 0) for x, y in pc], 3)
            for pc in pieces
        ]
        joined = rg.Curve.JoinCurves(segs, 0.05)
        crv = joined[0] if joined else None
    if crv is not None and not crv.IsClosed:
        crv.MakeClosed(0.5)
    return crv


def closed_polyline(pts):
    p = [rg.Point3d(x, y, 0) for x, y in pts]
    return rg.PolylineCurve(p + [p[0]])


def offset_closed(curve, d, tol, inward):
    """Offset a closed planar curve by |d|, picking the inside or outside result by area."""
    best = None
    for sign in (1.0, -1.0):
        res = curve.Offset(rg.Plane.WorldXY, sign * abs(d), tol, rg.CurveOffsetCornerStyle.Sharp)
        if not res:
            continue
        c = res[0] if len(res) == 1 else (rg.Curve.JoinCurves(res, tol) or res)[0]
        if not c.IsClosed:
            continue
        a = rg.AreaMassProperties.Compute(c).Area
        if best is None or (a < best[0]) == inward:
            best = (a, c)
    return best[1] if best else None


def volume(b):
    mp = rg.VolumeMassProperties.Compute(b)
    return mp.Volume if mp else 0.0


def biggest(breps):
    breps = [b for b in (breps or []) if b is not None and b.IsValid]
    return max(breps, key=volume) if breps else None


def intersect(a, b, tol):
    return rg.Brep.CreateBooleanIntersection(a, b, tol)


# ----------------------------------------------------------------------------- doc helpers


def layer(path, color=None):
    doc = sc.doc
    idx = doc.Layers.FindByFullPath(path, -1)
    if idx >= 0:
        return idx
    parent = None
    parts = path.split("::")
    for i in range(len(parts)):
        sub = "::".join(parts[: i + 1])
        idx = doc.Layers.FindByFullPath(sub, -1)
        if idx < 0:
            L = Rhino.DocObjects.Layer()
            L.Name = parts[i]
            if parent is not None:
                L.ParentLayerId = doc.Layers[parent].Id
            if color is not None and i == len(parts) - 1:
                L.Color = color
            idx = doc.Layers.Add(L)
        parent = idx
    return parent


def clear_previous():
    doc = sc.doc
    root = doc.Layers.FindByFullPath(ROOT_LAYER, -1)
    if root < 0:
        return
    ids = set()
    for L in doc.Layers:
        if L.FullPath == ROOT_LAYER or L.FullPath.startswith(ROOT_LAYER + "::"):
            for o in doc.Objects.FindByLayer(L) or []:
                ids.add(o.Id)
    for i in ids:
        doc.Objects.Delete(i, True)


def add(geom, path, name, user=None, scale=1.0):
    doc = sc.doc
    if scale != 1.0:
        geom.Transform(rg.Transform.Scale(rg.Point3d.Origin, scale))
    a = Rhino.DocObjects.ObjectAttributes()
    a.LayerIndex = layer(path)
    a.Name = name
    for k, v in (user or {}).items():
        a.SetUserString(str(k), str(v))
    if isinstance(geom, rg.Brep):
        return doc.Objects.AddBrep(geom, a)
    return doc.Objects.Add(geom, a)


# ----------------------------------------------------------------------------- build


def build():
    t0 = time.time()
    spec, bp, folder = _load()
    doc = sc.doc
    scale = Rhino.RhinoMath.UnitScale(Rhino.UnitSystem.Millimeters, doc.ModelUnitSystem)
    tol = max(doc.ModelAbsoluteTolerance / scale if scale else 0.01, 0.001)
    p = bp["params"]
    base = _pick(BASE_THICKNESS, p["base_thickness"])
    lug_depth = _pick(LUG_DEPTH, p["lug_depth"])
    shank = _pick(SHANK_LUG_DEPTH, p["shank_lug_depth"])
    draft = _pick(DRAFT_DEG, p["draft_deg"])
    margin = _pick(EDGE_MARGIN, p["edge_margin"])
    logo_depth = min(_pick(LOGO_DEPTH, p["logo_depth"]), 0.5 * base)
    wall_h = _pick(WALL_HEIGHT, p["wall_height"])
    rk = bp["rocker"]
    rocker = Rocker(rk["x"], rk["z"], rk["apex_x"], rk["heel_x"], TOE_SPRING, HEEL_LIFT)
    log = []
    clear_previous()

    # outline: degree-3 interpolated NURBS (periodic, or pieces joined at kinks)
    outline = make_outline(bp["outline_pieces"])
    if outline is None or not outline.IsClosed:
        raise RuntimeError("outline curve could not be closed")
    bb = outline.GetBoundingBox(True)
    box = (bb.Min.X - 2, bb.Max.X + 2, bb.Min.Y - 10, bb.Max.Y + 10)
    zmax = max(rocker.zs) + lug_depth + base + wall_h + 20.0
    Lu = lug_depth
    out_prism = prism(outline, -20.0, zmax, tol)

    def make_band(lo, hi, wide=0.0):
        bx = (box[0], box[1], box[2] - wide, box[3] + wide)
        b = band(rocker, lo, hi, bx, tol, SMOOTH)
        return b

    slab = biggest(intersect(out_prism, make_band(Lu, Lu + base), tol))
    if slab is None and SMOOTH:
        log.append("smooth band intersection failed; retried with a faceted band")
        slab = biggest(intersect(out_prism, band(rocker, Lu, Lu + base, box, tol, False), tol))
    if slab is None:
        raise RuntimeError("could not build the base slab")

    if wall_h > 0:
        inner = offset_closed(outline, p.get("wall_thickness", 2.0), tol, inward=True)
        outer = (
            offset_closed(outline, p.get("flare_out", 0.0), tol, inward=False)
            if p.get("flare_out", 0.0) > 0
            else outline
        )
        if inner is not None:
            ring = rg.Brep.CreateBooleanDifference(
                prism(outer, -20.0, zmax, tol), prism(inner, -20.0, zmax, tol), tol
            )
            ring = biggest(ring)
            if ring is not None:
                ring = biggest(
                    intersect(ring, make_band(Lu + 0.5 * base, Lu + base + wall_h, 10.0), tol)
                )
            if ring is not None:
                u = rg.Brep.CreateBooleanUnion([slab, ring], tol)
                if u and len(u) == 1:
                    slab = u[0]
                    log.append("sidewall %.1f mm added" % wall_h)
                else:
                    log.append("sidewall union failed (skipped)")

    cut_tools = [("logo", bp.get("logo"), logo_depth)] + [
        (r["id"], r["points"], r["depth"]) for r in bp.get("recesses", [])
    ]
    for name, pts, depth in cut_tools:
        if not pts or depth <= 0:
            continue
        tool = biggest(
            intersect(
                prism(closed_polyline(pts), -20.0, zmax, tol), make_band(Lu - 1.0, Lu + depth), tol
            )
        )
        if tool is None:
            log.append("%s: recess tool empty" % name)
            continue
        res = rg.Brep.CreateBooleanDifference(slab, tool, tol)
        if res and len(res) == 1:
            slab = res[0]
            log.append("%s recessed %.2f mm" % (name, depth))
        else:
            log.append("%s: recess failed (skipped)" % name)

    inset = offset_closed(outline, margin, tol, inward=True) if margin > 0 else outline
    inset_prism = prism(inset if inset is not None else outline, -20.0, zmax, tol)
    zones = {}
    lug_breps, failed = [], []
    lugs = list(bp.get("lugs", [])) + (list(bp.get("regions", [])) if INCLUDE_REGIONS else [])
    for lg in lugs:
        depth = min(shank if lg.get("zone") == "midfoot" else lug_depth, Lu)
        try:
            crv = closed_polyline(lg["points"])
            xs = [q[0] for q in lg["points"]]
            zr = [rocker.z(min(xs) + (max(xs) - min(xs)) * i / 7.0) for i in range(8)]
            zb, zt = min(zr) + Lu - depth - 1.0, max(zr) + Lu + 1.0
            if draft > 0:
                top = crv.DuplicateCurve()
                top.Translate(rg.Vector3d(0, 0, zt))
                cands = []
                for sgn in (1.0, -1.0):
                    r = rg.Brep.CreateFromTaperedExtrude(
                        top,
                        zt - zb,
                        -rg.Vector3d.ZAxis,
                        rg.Point3d(0, 0, zt),
                        sgn * math.radians(draft),
                        rg.ExtrudeCornerType.Sharp,
                        tol,
                        math.radians(1),
                    )
                    if r:
                        c = r[0].CapPlanarHoles(tol)
                        if c is not None:
                            cands.append(_orient(c))
                tool = (
                    min(cands, key=volume) if cands else prism(crv, zb, zt, tol)
                )  # narrowing towards the ground
            else:
                tool = prism(crv, zb, zt, tol)
            key = round(depth, 3)
            if key not in zones:
                # lugs reach half a base thickness into the slab: unions of overlapping solids are
                # robust, face-to-face (near-coplanar) contact is not
                zones[key] = biggest(
                    intersect(inset_prism, make_band(Lu - depth, Lu + 0.5 * base), tol)
                )
            # keep every piece: a lug crossing the inset outline (or a concave one) can split
            pieces = [
                b
                for b in (intersect(tool, zones[key], tol) or [])
                if b is not None and b.IsValid and volume(b) > 1e-6
            ]
            if not pieces:
                failed.append((lg["id"], "empty after clipping"))
                continue
            for piece in pieces:
                lug_breps.append((lg["id"], piece))
        except Exception as exc:  # one bad lug never stops the build
            failed.append((lg["id"], str(exc)))
    outsole = slab
    ok_ids = []
    if lug_breps:
        u = rg.Brep.CreateBooleanUnion([slab] + [b for _, b in lug_breps], tol)
        if u and len(u) == 1 and u[0].IsValid and volume(u[0]) >= volume(slab):
            outsole = u[0]
            ok_ids = sorted({i for i, _ in lug_breps})
        else:
            log.append("batched union failed; adding lugs one by one")
            for lid, b in lug_breps:
                u = rg.Brep.CreateBooleanUnion([outsole, b], tol)
                # accept only a single valid solid that did not lose volume
                if u and len(u) == 1 and u[0].IsValid and volume(u[0]) >= 0.999 * volume(outsole):
                    outsole = u[0]
                    if lid not in ok_ids:
                        ok_ids.append(lid)
                else:
                    failed.append((lid, "union failed"))
    outsole.MergeCoplanarFaces(tol)

    # --- add to the document
    color = {
        "Outline": (0, 0, 0),
        "Lugs": (31, 111, 224),
        "Outsole": (90, 90, 95),
        "Reference": (255, 255, 255),
    }
    import System

    for k, c in color.items():
        layer(ROOT_LAYER + "::" + k, System.Drawing.Color.FromArgb(c[0], c[1], c[2]))
    add(outline, ROOT_LAYER + "::Outline", "outline", {"spec_id": "outline"}, scale)
    for lg in lugs:
        add(
            closed_polyline(lg["points"]),
            ROOT_LAYER + "::Lugs",
            lg["id"],
            {"spec_id": lg["id"], "zone": lg.get("zone") or ""},
            scale,
        )
    vol = volume(outsole)
    bbo = outsole.GetBoundingBox(True)
    oid = add(
        outsole,
        ROOT_LAYER + "::Outsole",
        "Outsole",
        {
            "base_thickness": base,
            "lug_depth": lug_depth,
            "shank_lug_depth": shank,
            "draft_deg": draft,
            "toe_spring": "%.2f" % rocker.zs[-1],
            "heel_lift": "%.2f" % rocker.zs[0],
            "lugs_ok": len(ok_ids),
            "lugs_failed": len(failed),
            "spec_version": spec.get("schema_version", ""),
            "estimated": "spec not confirmed - values are estimated"
            if not spec.get("confirmed")
            else "confirmed",
        },
        scale,
    )
    ref = bp.get("reference_image")
    if ADD_PICTURE_FRAME and ref and os.path.exists(os.path.join(folder, ref["file"])):
        o, xv, yv = ref["origin"], ref["x_vec"], ref["y_vec"]
        plane = rg.Plane(
            rg.Point3d(o[0], o[1], -1.0), rg.Vector3d(xv[0], xv[1], 0), rg.Vector3d(yv[0], yv[1], 0)
        )
        w, h = math.hypot(*xv), math.hypot(*yv)
        if scale != 1.0:
            plane.Transform(rg.Transform.Scale(rg.Point3d.Origin, scale))
            w, h = w * scale, h * scale
        pid = doc.Objects.AddPictureFrame(
            plane, os.path.join(folder, ref["file"]), False, w, h, False, False
        )
        if pid:
            ro = doc.Objects.FindId(pid)
            ro.Attributes.LayerIndex = layer(ROOT_LAYER + "::Reference")
            ro.Attributes.Name = "source image (true scale)"
            ro.CommitChanges()
    doc.Views.Redraw()
    result = {
        "ok": bool(outsole.IsValid and outsole.IsSolid),
        "is_valid": bool(outsole.IsValid),
        "is_solid": bool(outsole.IsSolid),
        "volume_mm3": vol,
        "bbox": [bbo.Min.X, bbo.Min.Y, bbo.Min.Z, bbo.Max.X, bbo.Max.Y, bbo.Max.Z],
        "lugs_ok": len(ok_ids),
        "lugs_failed": failed,
        "slab_volume_mm3": volume(slab),
        "lug_piece_volumes": {
            i: sum(volume(b) for j, b in lug_breps if j == i) for i in {j for j, _ in lug_breps}
        },
        "outline_area_mm2": rg.AreaMassProperties.Compute(outline).Area,
        "params": {
            "base": base,
            "lug_depth": lug_depth,
            "shank": shank,
            "draft": draft,
            "smooth": SMOOTH,
            "toe_spring": rocker.zs[-1],
            "heel_lift": rocker.zs[0],
            "wall_height": wall_h,
        },
        "log": log,
        "seconds": time.time() - t0,
        "object_id": str(oid),
    }
    msg = "sole2cad: outsole %s, volume %.0f mm3, %d lugs added, %d failed (%.1fs)" % (
        "VALID SOLID" if result["ok"] else "NOT A VALID SOLID",
        vol,
        len(ok_ids),
        len(failed),
        result["seconds"],
    )
    print(msg)
    for line in log:
        print("  " + line)
    out = os.environ.get("SOLE2CAD_RESULT")
    if out:
        with open(out, "w", encoding="utf-8") as fh:
            json.dump(result, fh, indent=2)
    return result


if __name__ == "__main__":
    build()
