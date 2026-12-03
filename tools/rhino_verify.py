#! python3
"""sole2cad export check, run INSIDE Rhino 8/9 (Python 3).

Started by `sole2cad verify-rhino <export_dir>` (which launches Rhino with this script), or by
hand: set the folder below, then Tools > Script Editor > Open > Run.

Checks, all on headless documents so the user's open file is never touched:
  1. sole2cad.3dm  - units mm, expected layers, outline length = spec length, reference image
  2. outsole.step  - imports, every brep IsValid and IsSolid, volume within 2 % and bbox within
                     0.5 mm of the OpenCascade solid (build_log.json)
  3. sole2cad.dxf  - imports with its layers
  4. build_in_rhino.py - runs, produces a valid closed solid; volume within 2 % / bbox within
                     0.5 mm of OpenCascade; base / lug thickness measured by vertical rays
Writes rhino_check.json next to the exports.
"""

import json
import os
import runpy
import time
import traceback

import Rhino
import Rhino.Geometry as rg
import scriptcontext as sc

EXPORT_DIR = os.environ.get("SOLE2CAD_EXPORT_DIR") or r"C:\path\to\outputs\my_sole\export"
OUT = os.environ.get("SOLE2CAD_CHECK_OUT") or os.path.join(EXPORT_DIR, "rhino_check.json")
VOL_TOL = 0.02
BBOX_TOL = 0.5
EXPECTED_LAYERS = [
    "sole2cad::Curves::Outline",
    "sole2cad::Curves::Tread",
    "sole2cad::Curves::Sections",
    "sole2cad::Curves::SideProfile",
    "sole2cad::Curves::Logo",
    "sole2cad::Solids::Outsole",
    "sole2cad::Reference::SourceImage",
    "sole2cad::Annotations",
]


def _bbox(b):
    bb = b.GetBoundingBox(True)
    return [bb.Min.X, bb.Min.Y, bb.Min.Z, bb.Max.X, bb.Max.Y, bb.Max.Z]


def _occ_bbox(log):
    d = log["validation"]["bbox"]
    return [d["xmin"], d["ymin"], d["zmin"], d["xmax"], d["ymax"], d["zmax"]]


def _bbox_dev(a, b):
    return max(abs(x - y) for x, y in zip(a, b))


def _volume(b):
    mp = rg.VolumeMassProperties.Compute(b)
    return mp.Volume if mp else 0.0


def _breps(doc):
    out = []
    for o in doc.Objects:
        g = o.Geometry
        if isinstance(g, rg.Extrusion):
            g = g.ToBrep(True)
        if isinstance(g, rg.Brep):
            out.append(g)
    return out


def _ray_walls(brep, pts):
    """Material segment lengths along vertical rays at plan points."""
    segs = []
    for x, y in pts:
        line = rg.LineCurve(rg.Point3d(x, y, -200), rg.Point3d(x, y, 300))
        ok, _, ip = rg.Intersect.Intersection.CurveBrep(line, brep, 0.001)
        if not ok or ip is None or len(ip) < 2:
            continue
        zs = sorted(p.Z for p in ip)
        segs += [zs[i + 1] - zs[i] for i in range(0, len(zs) - 1, 2)]
    return segs


def check_3dm(spec, res):
    path = os.path.join(EXPORT_DIR, "sole2cad.3dm")
    f = Rhino.FileIO.File3dm.Read(path)
    layers = [L.FullPath for L in f.AllLayers]
    count = {}
    for o in f.Objects:
        lp = f.AllLayers.FindIndex(o.Attributes.LayerIndex).FullPath
        count[lp] = count.get(lp, 0) + 1
    outline = [o for o in f.Objects if (o.Attributes.Name or "").startswith("outline")]
    length = None
    if outline:
        bb = outline[0].Geometry.GetBoundingBox(True)
        length = bb.Max.X - bb.Min.X
    spec_len = spec["outline"]["measures"]["overall_length"]["value"]
    ref = [
        o
        for o in f.Objects
        if f.AllLayers.FindIndex(o.Attributes.LayerIndex).FullPath
        == "sole2cad::Reference::SourceImage"
    ]
    ref_ok = False
    ref_note = "no reference image object"
    if ref:
        mi = ref[0].Attributes.MaterialIndex
        mat = f.AllMaterials.FindIndex(mi) if mi >= 0 else None
        tex = mat.GetBitmapTexture() if mat else None
        tex_file = tex.FileReference.FullPath if tex is not None else ""
        bb = ref[0].Geometry.GetBoundingBox(True)
        ref_ok = bool(tex_file) and os.path.exists(tex_file)
        ref_note = "texture %s, plane %.1f x %.1f mm" % (
            os.path.basename(tex_file),
            bb.Max.X - bb.Min.X,
            bb.Max.Y - bb.Min.Y,
        )
    units = str(f.Settings.ModelUnitSystem)
    missing = [L for L in EXPECTED_LAYERS if L not in layers]
    res["3dm"] = {
        "units": units,
        "units_ok": units == "Millimeters",
        "layers_missing": missing,
        "objects_per_layer": count,
        "outline_length_mm": length,
        "spec_length_mm": spec_len,
        "length_ok": length is not None and abs(length - spec_len) <= 0.5,
        "reference_image_ok": ref_ok,
        "reference_image": ref_note,
        "doc_strings": f.Strings.Count,
    }
    res["3dm"]["ok"] = res["3dm"]["units_ok"] and not missing and res["3dm"]["length_ok"]


def check_step(log, res):
    path = os.path.join(EXPORT_DIR, "outsole.step")
    doc = Rhino.RhinoDoc.CreateHeadless(None)
    try:
        doc.ModelUnitSystem = Rhino.UnitSystem.Millimeters
        imported = doc.Import(path)
        breps = _breps(doc)
        occ_v = log["validation"]["volume_mm3"]
        info = []
        for b in breps:
            v = _volume(b)
            info.append(
                {
                    "valid": b.IsValid,
                    "solid": b.IsSolid,
                    "volume_mm3": v,
                    "faces": b.Faces.Count,
                    "bbox": _bbox(b),
                }
            )
        main = max(info, key=lambda d: d["volume_mm3"]) if info else None
        res["step"] = {
            "imported": bool(imported),
            "units": str(doc.ModelUnitSystem),
            "breps": len(info),
            "all_valid": all(d["valid"] for d in info) and bool(info),
            "all_solid": all(d["solid"] for d in info) and bool(info),
            "volume_mm3": main["volume_mm3"] if main else None,
            "occ_volume_mm3": occ_v,
            "volume_dev": (main["volume_mm3"] / occ_v - 1.0) if main else None,
            "bbox_dev_mm": _bbox_dev(main["bbox"], _occ_bbox(log)) if main else None,
            "faces": main["faces"] if main else None,
        }
        s = res["step"]
        s["ok"] = (
            s["all_valid"]
            and s["all_solid"]
            and abs(s["volume_dev"]) <= VOL_TOL
            and s["bbox_dev_mm"] <= BBOX_TOL
        )
    finally:
        doc.Dispose()


def check_dxf(res):
    path = os.path.join(EXPORT_DIR, "sole2cad.dxf")
    doc = Rhino.RhinoDoc.CreateHeadless(None)
    try:
        doc.ModelUnitSystem = Rhino.UnitSystem.Millimeters
        imported = doc.Import(path)
        names = sorted({L.Name for L in doc.Layers if not L.IsDeleted})
        n = sum(1 for _ in doc.Objects)
        need = ["OUTLINE", "TREAD_LUGS", "SIDE_PROFILE", "ANNOTATIONS"]
        res["dxf"] = {
            "imported": bool(imported),
            "layers": names,
            "objects": n,
            "layers_missing": [x for x in need if x not in names],
        }
        res["dxf"]["ok"] = bool(imported) and n > 0 and not res["dxf"]["layers_missing"]
    finally:
        doc.Dispose()


def check_build_script(log, res):
    script = os.path.join(EXPORT_DIR, "build_in_rhino.py")
    out = os.path.join(EXPORT_DIR, "rhino_build_result.json")
    doc = Rhino.RhinoDoc.CreateHeadless(None)
    old = sc.doc
    try:
        doc.ModelUnitSystem = Rhino.UnitSystem.Millimeters
        doc.ModelAbsoluteTolerance = 0.01
        sc.doc = doc
        os.environ["SOLE2CAD_SPEC"] = os.path.join(EXPORT_DIR, "spec.json")
        os.environ["SOLE2CAD_RESULT"] = out
        t0 = time.time()
        mod = runpy.run_path(script, run_name="sole2cad_build")
        r = mod["build"]()
        occ_v = log["validation"]["volume_mm3"]
        outsole = [o for o in doc.Objects if o.Attributes.Name == "Outsole"]
        b = outsole[0].Geometry if outsole else None
        walls = []
        if b is not None:
            bb = b.GetBoundingBox(True)
            xs = [bb.Min.X + (bb.Max.X - bb.Min.X) * f for f in (0.15, 0.3, 0.45, 0.6, 0.75, 0.9)]
            ys = [bb.Min.Y + (bb.Max.Y - bb.Min.Y) * f for f in (0.3, 0.5, 0.7)]
            walls = _ray_walls(b, [(x, y) for x in xs for y in ys])
        p = r["params"]
        res["build_script"] = {
            "ran": True,
            "seconds": time.time() - t0,
            "valid": r["is_valid"],
            "solid": r["is_solid"],
            "volume_mm3": r["volume_mm3"],
            "occ_volume_mm3": occ_v,
            "volume_dev": r["volume_mm3"] / occ_v - 1.0,
            "bbox_dev_mm": _bbox_dev(r["bbox"], _occ_bbox(log)),
            "lugs_ok": r["lugs_ok"],
            "lugs_failed": r["lugs_failed"],
            "slab_volume_mm3": r.get("slab_volume_mm3"),
            "lug_piece_volumes": r.get("lug_piece_volumes"),
            "occ_slab_volume_mm3": log["validation"].get("slab_volume_mm3"),
            "outline_area_mm2": r.get("outline_area_mm2"),
            "occ_outline_area_mm2": log["validation"].get("outline_area_mm2"),
            "base_thickness_param": p["base"],
            "lug_depth_param": p["lug_depth"],
            "ray_wall_min_mm": min(walls) if walls else None,
            "ray_wall_max_mm": max(walls) if walls else None,
            "log": r["log"],
            "picture_frame": any(
                (o.Attributes.Name or "").startswith("source image") for o in doc.Objects
            ),
        }
        s = res["build_script"]
        s["ok"] = (
            s["valid"]
            and s["solid"]
            and abs(s["volume_dev"]) <= VOL_TOL
            and s["bbox_dev_mm"] <= BBOX_TOL
        )
    except Exception:
        res["build_script"] = {"ran": False, "ok": False, "error": traceback.format_exc()}
    finally:
        sc.doc = old
        doc.Dispose()


def main():
    res = {
        "rhino_version": str(Rhino.RhinoApp.Version),
        "export_dir": EXPORT_DIR,
        "started": time.ctime(),
    }
    try:
        with open(os.path.join(EXPORT_DIR, "build_log.json"), encoding="utf-8") as fh:
            log = json.load(fh)
        with open(os.path.join(EXPORT_DIR, "spec.json"), encoding="utf-8") as fh:
            spec = json.load(fh)
        for name, fn, args in (
            ("3dm", check_3dm, (spec, res)),
            ("step", check_step, (log, res)),
            ("dxf", check_dxf, (res,)),
            ("build_script", check_build_script, (log, res)),
        ):
            try:
                fn(*args)
            except Exception:
                res[name] = {"ok": False, "error": traceback.format_exc()}
        bs = res.get("build_script", {})
        res["summary"] = {
            "all_ok": all(res.get(k, {}).get("ok") for k in ("3dm", "step", "dxf", "build_script")),
            "3dm_ok": res.get("3dm", {}).get("ok"),
            "step_ok": res.get("step", {}).get("ok"),
            "dxf_ok": res.get("dxf", {}).get("ok"),
            "build_ok": bs.get("ok"),
            "build_valid": bs.get("valid"),
            "build_solid": bs.get("solid"),
            "build_volume": bs.get("volume_mm3"),
            "step_volume_dev": res.get("step", {}).get("volume_dev"),
            "build_volume_dev": bs.get("volume_dev"),
        }
    except Exception:
        res["fatal"] = traceback.format_exc()
    with open(OUT, "w", encoding="utf-8") as fh:
        json.dump(res, fh, indent=2, default=str)
    print("sole2cad rhino check written to " + OUT)


main()
