"""The .3dm deliverable, written with rhino3dm (no Rhino licence needed).

Layer tree
  sole2cad
    Curves      Outline, Tread, TreadTops, Regions, Recesses, Sections, SectionLines,
                SideProfile, Logo, Materials
    Solids      Outsole   (MESH of the OpenCascade solid - see below)
    Reference   SourceImage (plane surface textured with the source page, true scale)
    Annotations (text dots with key spec values)

Why the solid is a mesh here: rhino3dm can read/write B-reps but cannot build them from
OpenCascade geometry (it has no booleans or surface-trimming tools), and hand-translating OCC
faces/trims into OpenNURBS topology would be fragile. So the .3dm carries exact NURBS
*curves* plus a mesh preview of the solid; the editable NURBS solid comes from
build_in_rhino.py (recommended) or outsole.step.
"""

from __future__ import annotations

import json
import struct
from pathlib import Path

import numpy as np
import rhino3dm as r

from ..geometry.curves import Nurbs
from ..geometry.solid import BuildResult
from ..spec import Spec, Status
from .layout import annotation_lines

LAYER_TREE = {
    "Curves": [
        "Outline",
        "Tread",
        "TreadTops",
        "Regions",
        "Recesses",
        "Sections",
        "SectionLines",
        "SideProfile",
        "Logo",
        "Materials",
    ],
    "Solids": ["Outsole"],
    "Reference": ["SourceImage"],
    "Annotations": [],
}
LAYER_COLORS = {
    "Outline": (0, 0, 0),
    "Tread": (31, 111, 224),
    "TreadTops": (127, 176, 255),
    "Regions": (150, 150, 150),
    "Recesses": (160, 0, 160),
    "Sections": (220, 30, 30),
    "SectionLines": (220, 0, 220),
    "SideProfile": (0, 140, 90),
    "Logo": (200, 160, 0),
    "Materials": (138, 43, 226),
    "Outsole": (90, 90, 95),
    "SourceImage": (255, 255, 255),
}


def png_size(path: Path) -> tuple[int, int]:
    with open(path, "rb") as fh:
        head = fh.read(24)
    w, h = struct.unpack(">II", head[16:24])
    return int(w), int(h)


def _nurbs_curve(nb: Nurbs) -> r.NurbsCurve:
    n = len(nb.poles)
    c = r.NurbsCurve(3, False, nb.degree + 1, n)
    for i, (x, y, z) in enumerate(nb.poles):
        c.Points[i] = r.Point4d(float(x), float(y), float(z), 1.0)
    for i, k in enumerate(nb.rhino_knots):
        c.Knots[i] = float(k)
    return c


def _polyline(points3) -> r.PolylineCurve:
    return r.PolylineCurve([r.Point3d(float(x), float(y), float(z)) for x, y, z in points3])


class _Writer:
    def __init__(self):
        self.f = r.File3dm()
        self.f.Settings.ModelUnitSystem = r.UnitSystem.Millimeters
        self.f.Settings.ModelAbsoluteTolerance = 0.01
        self.f.Settings.ModelAngleToleranceDegrees = 1.0
        self.layers: dict[str, int] = {}
        root = self._add_layer("sole2cad", None, (0, 0, 0))
        for group, children in LAYER_TREE.items():
            gi = self._add_layer(group, root, (0, 0, 0))
            self.layers[group] = gi
            for ch in children:
                self.layers[ch] = self._add_layer(ch, gi, LAYER_COLORS.get(ch, (0, 0, 0)))

    def _add_layer(self, name, parent_index, color):
        L = r.Layer()
        L.Name = name
        L.Color = (*color, 255)
        if parent_index is not None:
            L.ParentLayerId = self.f.Layers[parent_index].Id
        return self.f.Layers.Add(L)

    def attrs(self, layer: str, name: str = "", user: dict | None = None) -> r.ObjectAttributes:
        a = r.ObjectAttributes()
        a.LayerIndex = self.layers[layer]
        a.Name = name
        for k, v in (user or {}).items():
            a.SetUserString(str(k), str(v))
        return a


def write_3dm(spec: Spec, res: BuildResult, path: Path, source_png: Path | None, mesh=None) -> dict:
    w = _Writer()
    f = w.f
    counts: dict[str, int] = {}

    def add(geom, layer, name="", user=None):
        f.Objects.Add(geom, w.attrs(layer, name, user))
        counts[layer] = counts.get(layer, 0) + 1

    # --- curves (plan at z = 0)
    for i, nb in enumerate(res.outline.nurbs):
        add(
            _nurbs_curve(nb),
            "Outline",
            f"outline_{i}",
            {
                "spec_id": "outline",
                "status": spec.outline.status.value,
                "source": spec.outline.provenance[0].source_file if spec.outline.provenance else "",
            },
        )
    used = {lid: d for lid, _, d in res.lug_polys}
    lstat = {x.id: x for x in res.lugs}
    for lug in spec.tread.lugs:
        p = np.asarray(lug.polygon)
        p3 = np.column_stack([np.vstack([p, p[:1]]), np.zeros(len(p) + 1)])
        st = lstat.get(lug.id)
        add(
            _polyline(p3),
            "Tread",
            lug.id,
            {
                "spec_id": lug.id,
                "zone": lug.zone or "",
                "depth_mm": f"{used[lug.id]:.2f}" if lug.id in used else "",
                "build_status": st.status if st else "",
                "build_note": st.reason if st else "",
                "status": lug.status.value,
                "confidence": f"{lug.confidence:.2f}",
            },
        )
        if lug.inner_polygon:
            q = np.asarray(lug.inner_polygon)
            add(
                _polyline(np.column_stack([np.vstack([q, q[:1]]), np.zeros(len(q) + 1)])),
                "TreadTops",
                f"{lug.id}_top",
            )
    for reg in spec.tread.regions:
        p = np.asarray(reg.polygon)
        add(
            _polyline(np.column_stack([np.vstack([p, p[:1]]), np.zeros(len(p) + 1)])),
            "Regions",
            reg.id,
            {"spec_id": reg.id, "status": reg.status.value},
        )
    for rid, p, depth in res.recess_polys:
        add(
            _polyline(np.column_stack([np.vstack([p, p[:1]]), np.zeros(len(p) + 1)])),
            "Recesses",
            rid,
            {"depth_mm": depth},
        )
    for z in spec.material_zones:
        if len(z.polygon) >= 3:
            p = np.asarray(z.polygon)
            add(
                _polyline(np.column_stack([np.vstack([p, p[:1]]), np.zeros(len(p) + 1)])),
                "Materials",
                f"{z.material}_{z.id}",
                {"spec_id": z.id, "material": z.material, "label": z.label or ""},
            )
        elif z.location is not None:
            add(
                r.TextDot(z.material, r.Point3d(z.location[0], z.location[1], 0)),
                "Materials",
                z.id,
                {"material": z.material},
            )
    if res.logo_poly is not None:
        p = res.logo_poly
        add(
            _polyline(np.column_stack([np.vstack([p, p[:1]]), np.zeros(len(p) + 1)])),
            "Logo",
            "logo",
            {"recess_mm": res.params.logo_depth},
        )
    # section lines on the plan; section profiles placed vertically on their cut
    for s in spec.sections:
        if s.line_path:
            lp = np.asarray(s.line_path)
            add(
                _polyline(np.column_stack([lp, np.zeros(len(lp))])),
                "SectionLines",
                f"line_{s.label}",
                {"section": s.label},
            )
        if s.profile:
            prof = np.asarray(s.profile)
            if s.line_start and s.line_end:
                a, b = np.asarray(s.line_start), np.asarray(s.line_end)
                if s.orientation == "longitudinal" and a[0] > b[0]:
                    a, b = b, a  # s runs from the heel end
                d = (b - a) / (np.linalg.norm(b - a) + 1e-9)
                p3 = np.column_stack(
                    [a[0] + d[0] * prof[:, 0], a[1] + d[1] * prof[:, 0], prof[:, 1]]
                )
                note = "placed on its section line (vertical plane), z from the drawn ground side"
            else:
                pts = np.asarray(spec.outline.points)
                p3 = np.column_stack(
                    [prof[:, 0], np.full(len(prof), pts[:, 1].min() - 60), prof[:, 1]]
                )
                note = "no section line: placed beside the plan"
            p3 = np.vstack([p3, p3[:1]])
            add(
                _polyline(p3),
                "Sections",
                f"section_{s.label}",
                {"section": s.label, "orientation": s.orientation, "placement": note},
            )
    # side profile (XZ) beside the medial edge
    ys = float(np.asarray(spec.outline.points)[:, 1].min()) - 30.0
    xs = np.linspace(0, res.length, 200)
    add(
        _polyline(np.column_stack([xs, np.full_like(xs, ys), res.rocker.z(xs)])),
        "SideProfile",
        "rocker_ground",
        {"note": "ground contact curve used for the solid", "source": res.rocker.source},
    )
    if spec.side_profile is not None:
        b = np.asarray(spec.side_profile.bottom_curve)
        add(
            _polyline(np.column_stack([b[:, 0], np.full(len(b), ys), b[:, 1]])),
            "SideProfile",
            "side_bottom_drawn",
        )
        if spec.side_profile.top_curve:
            t = np.asarray(spec.side_profile.top_curve)
            add(
                _polyline(np.column_stack([t[:, 0], np.full(len(t), ys), t[:, 1]])),
                "SideProfile",
                "side_top_drawn",
            )

    # --- solid as mesh
    if mesh is not None:
        m = r.Mesh()
        for x, y, z in mesh.vertices:
            m.Vertices.Add(float(x), float(y), float(z))
        for a_, b_, c_ in mesh.faces:
            m.Faces.AddFace(int(a_), int(b_), int(c_))
        m.Normals.ComputeNormals()
        m.Compact()
        v = res.validation
        add(
            m,
            "Outsole",
            "Outsole (mesh preview)",
            {
                "volume_mm3_occ": f"{v.get('volume_mm3', 0):.3f}",
                "valid_occ": v.get("valid"),
                "closed_occ": v.get("closed"),
                "note": "Mesh of the OpenCascade solid. For an editable NURBS solid run build_in_rhino.py or import outsole.step.",
            },
        )

    # --- reference image at true scale (plan frame of the bottom view)
    ref_info = {}
    bottom = next(
        (vw for vw in spec.views if vw.type.value == "bottom" and vw.transform is not None), None
    )
    if source_png is not None and bottom is not None:
        W, H = png_size(source_png)
        t = bottom.transform

        def P(u, v):
            return np.array([t.a * u + t.b * v + t.c, t.d * u + t.e * v + t.f])

        o, px, py = P(0, H), P(W, H), P(0, 0)
        xv, yv = px - o, py - o
        plane = r.Plane(
            r.Point3d(o[0], o[1], -1.0), r.Vector3d(xv[0], xv[1], 0), r.Vector3d(yv[0], yv[1], 0)
        )
        srf = r.PlaneSurface(
            plane,
            r.Interval(0, float(np.linalg.norm(xv))),
            r.Interval(0, float(np.linalg.norm(yv))),
        )
        mat = r.Material()
        mat.Name = "sole2cad source image"
        tex = r.Texture()
        tex.FileName = str(source_png.resolve())
        mat.SetBitmapTexture(tex)
        mi = f.Materials.Add(mat)
        a = w.attrs(
            "SourceImage",
            "source image (true scale)",
            {
                "image": source_png.name,
                "mm_per_px": f"{np.linalg.norm(xv) / W:.5f}",
                "note": "Textured plane at z=-1 in the plan frame; use Rendered/Arctic display (or build_in_rhino.py adds a PictureFrame).",
            },
        )
        a.MaterialIndex = mi
        a.MaterialSource = r.ObjectMaterialSource.MaterialFromObject
        f.Objects.AddSurface(srf, a)
        counts["SourceImage"] = 1
        ref_info = {
            "origin": o.tolist(),
            "x_vec": xv.tolist(),
            "y_vec": yv.tolist(),
            "image_px": [W, H],
        }

    # --- annotations
    pts = np.asarray(spec.outline.points)
    x0, y0 = float(pts[:, 0].max()) + 20.0, float(pts[:, 1].max())
    for i, line in enumerate(annotation_lines(spec, res)):
        add(r.TextDot(line, r.Point3d(x0, y0 - 8.0 * i, 0)), "Annotations", f"note_{i}")

    # --- document user text
    est = [
        f"{p}={v.value:.3f}"
        for p, v in spec.iter_values()
        if v.status == Status.estimated and not p.startswith("tread.")
    ]
    mis = [
        p
        for p, v in spec.iter_values()
        if v.status == Status.missing and not p.startswith("tread.")
    ]
    doc_text = {
        "sole2cad.spec_version": spec.schema_version,
        "sole2cad.project": spec.meta.project_name,
        "sole2cad.sources": "; ".join(f"{s.name} sha256={s.sha256}" for s in spec.meta.sources),
        "sole2cad.confirmed": str(spec.confirmed),
        "sole2cad.confidential": str(spec.meta.confidential),
        "sole2cad.units": "mm",
        "sole2cad.build_params": json.dumps(
            {k: v for k, v in res.params.as_dict().items() if k != "sources"}
        ),
        "sole2cad.param_sources": json.dumps(res.params.sources),
        "sole2cad.rocker": res.rocker.source,
        "sole2cad.estimated_values": "\n".join(est),
        "sole2cad.missing_values": "\n".join(mis),
        "sole2cad.solid_method": res.method,
    }
    for k, v in doc_text.items():
        f.Strings[k] = v
    f.Write(str(path), 8)
    return {"layers": counts, "reference": ref_info}
