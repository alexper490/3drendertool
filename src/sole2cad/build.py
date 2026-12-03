"""`sole2cad build`: spec.json -> 2D curves, 3D solid, Rhino files, meshes, report.

Public API for the UI (Prompt 3):
    run_build(spec_path, outdir=None, overrides=None) -> BuildOutput
"""

from __future__ import annotations

import json
import shutil
import time
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

import numpy as np

from .export.drawings import write_dxf, write_svg
from .export.layout import build_items
from .export.report_html import write_report
from .export.rhino3dm_export import write_3dm
from .export.solids import render_thumbnail, write_meshes, write_step
from .geometry.params import resolve_params
from .geometry.solid import BuildResult, build_outsole
from .spec import Spec, load_spec


@dataclass
class BuildOutput:
    outdir: Path
    files: dict[str, Path]
    result: BuildResult
    log: dict


def _source_page(spec_path: Path, spec: Spec) -> Path | None:
    """The normalised page image the spec's pixel coordinates refer to."""
    bottom = next((v for v in spec.views if v.type.value == "bottom"), None)
    page = (bottom.page or 0) if bottom else 0
    cand = spec_path.parent / "pages" / f"page_{page:03d}.png"
    return cand if cand.is_file() else None


def build_params_json(res: BuildResult, spec: Spec, ref: dict, has_image: bool) -> dict:
    """Resolved inputs for build_in_rhino.py, so Rhino builds from exactly what OCC used."""
    oc = res.outline
    pieces = []
    if len(oc.segments) == 1:
        pieces.append(oc.points[:, :2].round(4).tolist())
    else:
        # per-segment interpolation points: rebuild from the NURBS end points + sampling
        from .export.layout import eval_nurbs

        for nb in oc.nurbs:
            pieces.append(eval_nurbs(nb, 40)[:, :2].round(4).tolist())
    rk = res.rocker
    xs = np.linspace(rk.xs[0], rk.xs[-1], 300)
    data = {
        "spec_version": spec.schema_version,
        "params": {k: v for k, v in res.params.as_dict().items() if k != "sources"},
        "param_sources": res.params.sources,
        "outline_pieces": pieces,
        "rocker": {
            "x": xs.round(4).tolist(),
            "z": rk.z(xs).round(4).tolist(),
            "apex_x": rk.apex_x,
            "heel_x": rk.heel_contact_x,
            "source": rk.source,
        },
        "lugs": [
            {
                "id": i,
                "points": p.round(4).tolist(),
                "depth": d,
                "zone": next((x.zone for x in res.lugs if x.id == i), None),
            }
            for i, p, d in res.lug_polys
        ],
        "regions": [
            {"id": r.id, "points": np.asarray(r.polygon).round(4).tolist(), "zone": r.zone}
            for r in spec.tread.regions
        ],
        "recesses": [
            {"id": i, "points": p.round(4).tolist(), "depth": d} for i, p, d in res.recess_polys
        ],
        "logo": res.logo_poly.round(4).tolist() if res.logo_poly is not None else None,
        "occ_reference": {
            "volume_mm3": res.validation.get("volume_mm3"),
            "bbox": res.validation.get("bbox"),
        },
    }
    if has_image and ref:
        data["reference_image"] = {"file": "source_page.png", **ref}
    return data


def run_build(
    spec_path: str | Path, outdir: str | Path | None = None, overrides: dict | None = None
) -> BuildOutput:
    t0 = time.time()
    spec_path = Path(spec_path)
    spec = load_spec(spec_path)
    outdir = Path(outdir) if outdir else spec_path.parent / "export"
    outdir.mkdir(parents=True, exist_ok=True)
    params = resolve_params(spec, overrides)
    res = build_outsole(spec, params)
    files: dict[str, Path] = {}
    timings = {"solid": time.time() - t0}

    items = build_items(spec, res)
    files["dxf"] = write_dxf(items, outdir / "sole2cad.dxf")
    files["svg"] = write_svg(items, outdir / "sole2cad.svg")
    files["step"] = write_step([res.outsole], outdir / "outsole.step")
    if res.zone_bodies:
        files["step_zones"] = write_step(
            [b for _, b in res.zone_bodies], outdir / "material_zones.step"
        )
    meshes = write_meshes(res, spec, outdir)
    files["stl"], files["glb"] = meshes["stl"], meshes["glb"]
    timings["exports"] = time.time() - t0 - timings["solid"]

    src_png = _source_page(spec_path, spec)
    img = None
    if src_png is not None:
        img = outdir / "source_page.png"
        shutil.copyfile(src_png, img)
    info3dm = write_3dm(spec, res, outdir / "sole2cad.3dm", img, meshes["_mesh"])
    files["3dm"] = outdir / "sole2cad.3dm"

    shutil.copyfile(spec_path, outdir / "spec.json")
    (outdir / "build_params.json").write_text(
        json.dumps(
            build_params_json(res, spec, info3dm.get("reference", {}), img is not None), indent=1
        ),
        encoding="utf-8",
    )
    tpl = (
        resources.files("sole2cad.export")
        .joinpath("templates/build_in_rhino.py")
        .read_text(encoding="utf-8")
    )
    files["rhino_script"] = outdir / "build_in_rhino.py"
    files["rhino_script"].write_text(tpl, encoding="utf-8")

    thumbs = {
        "bottom (tread)": render_thumbnail(meshes["_colored"], "bottom"),
        "side": render_thumbnail(meshes["_colored"], "side", (900, 260)),
        "3/4 from below": render_thumbnail(meshes["_colored"], "iso"),
    }
    import cv2

    for slug, im in zip(("bottom", "side", "iso"), thumbs.values(), strict=True):
        cv2.imwrite(str(outdir / f"thumb_{slug}.png"), im)
    rhino_check_path = outdir / "rhino_check.json"
    rhino_check = (
        json.loads(rhino_check_path.read_text(encoding="utf-8"))
        if rhino_check_path.is_file()
        else None
    )
    files["report"] = write_report(
        spec, res, files, thumbs, outdir / "export_report.html", rhino_check
    )
    log = {
        "method": res.method,
        "log": res.log,
        "validation": res.validation,
        "params": res.params.as_dict(),
        "lugs": [vars(x) for x in res.lugs],
        "files": {k: str(v) for k, v in files.items()},
        "layers_3dm": info3dm["layers"],
        "timings_s": {**timings, "total": time.time() - t0},
    }
    (outdir / "build_log.json").write_text(json.dumps(log, indent=2, default=str), encoding="utf-8")
    files["log"] = outdir / "build_log.json"
    return BuildOutput(outdir, files, res, log)
