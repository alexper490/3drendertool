#! python3
"""Open sole2cad.3dm in Rhino, run build_in_rhino.py into it, and save viewport captures:
  capture_top.png          Top view, Rendered mode: source image under the curves (trace check)
  capture_perspective.png  Perspective, Shaded mode: the native NURBS outsole from the script
Started by sole2cad.rhino.run_rhino_capture(); writes rhino_capture.json when done.
"""

import json
import os
import runpy
import traceback

import Rhino
import scriptcontext as sc
import System

EXP = os.environ.get("SOLE2CAD_EXPORT_DIR", "")
OUT = os.environ.get("SOLE2CAD_CAPTURE_OUT") or os.path.join(EXP, "rhino_capture.json")
res = {"files": []}


def capture(view_name, mode_name, path, layers_off=()):
    doc = sc.doc
    view = None
    for v in doc.Views:
        if v.ActiveViewport.Name == view_name:
            view = v
    if view is None:
        view = doc.Views.ActiveView
    doc.Views.ActiveView = view
    mode = Rhino.Display.DisplayModeDescription.FindByName(mode_name)
    if mode is not None:
        view.ActiveViewport.DisplayMode = mode
    for L in doc.Layers:
        L.IsVisible = not any(L.FullPath.startswith(p) for p in layers_off) or L.FullPath in (
            "sole2cad",
        )
    view.ActiveViewport.ZoomExtents()
    # textures load asynchronously: let Rhino idle and redraw before capturing
    for _ in range(20):
        view.Redraw()
        Rhino.RhinoApp.Wait()
        System.Threading.Thread.Sleep(250)
    bmp = view.CaptureToBitmap(System.Drawing.Size(1600, 1000))
    bmp.Save(path, System.Drawing.Imaging.ImageFormat.Png)
    res["files"].append(path)


try:
    path = os.path.join(EXP, "sole2cad.3dm")
    Rhino.RhinoApp.RunScript('_-Open "%s"' % path, False)
    doc = Rhino.RhinoDoc.ActiveDoc
    sc.doc = doc
    res["units"] = str(doc.ModelUnitSystem)
    res["objects"] = sum(1 for _ in doc.Objects)
    capture(
        "Top", "Rendered", os.path.join(EXP, "capture_top.png"), layers_off=("sole2cad::Solids",)
    )
    os.environ["SOLE2CAD_SPEC"] = os.path.join(EXP, "spec.json")
    mod = runpy.run_path(os.path.join(EXP, "build_in_rhino.py"), run_name="sole2cad_build")
    r = mod["build"]()
    res["build"] = {k: r[k] for k in ("ok", "is_valid", "is_solid", "volume_mm3", "lugs_ok")}
    capture(
        "Top",
        "Shaded",
        os.path.join(EXP, "capture_top_pictureframe.png"),
        layers_off=(
            "sole2cad::Solids",
            "sole2cad::Reference",
            "sole2cad::Annotations",
            "sole2cad::Rhino Build::Outsole",
        ),
    )
    capture(
        "Perspective",
        "Shaded",
        os.path.join(EXP, "capture_perspective.png"),
        layers_off=(
            "sole2cad::Solids",
            "sole2cad::Reference",
            "sole2cad::Rhino Build::Reference",
            "sole2cad::Annotations",
        ),
    )
    doc.Modified = False  # never prompt to save; the .3dm on disk is left untouched
except Exception:
    res["error"] = traceback.format_exc()
with open(OUT, "w", encoding="utf-8") as fh:
    json.dump(res, fh, indent=2)
