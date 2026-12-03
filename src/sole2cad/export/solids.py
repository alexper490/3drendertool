"""STEP (AP214, mm), STL, GLB with per-material colours, and simple PNG thumbnails."""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
import trimesh
from OCP.IFSelect import IFSelect_RetDone
from OCP.Interface import Interface_Static
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

from ..extract.geom import point_in_poly
from ..geometry.solid import BuildResult

MATERIAL_RGBA = {
    "rubber": (70, 70, 74, 255),
    "lug": (45, 45, 48, 255),
    "eva_exposed": (120, 190, 235, 255),
    "eva": (150, 210, 240, 255),
    "tpu": (240, 150, 40, 255),
    "logo": (230, 190, 0, 255),
}


def write_step(shapes: list, path: Path) -> Path:
    Interface_Static.SetCVal_s("write.step.schema", "AP214IS")
    Interface_Static.SetCVal_s("write.step.unit", "MM")
    w = STEPControl_Writer()
    for s in shapes:
        w.Transfer(s.wrapped, STEPControl_AsIs)
    if w.Write(str(path)) != IFSelect_RetDone:
        raise RuntimeError(f"STEP write failed: {path}")
    return path


def to_trimesh(shape, tol: float = 0.1) -> trimesh.Trimesh:
    verts, tris = shape.tessellate(tol, 0.3)
    v = np.array([[p.x, p.y, p.z] for p in verts])
    return trimesh.Trimesh(vertices=v, faces=np.array(tris), process=True)


def colored_mesh(res: BuildResult, spec) -> trimesh.Trimesh:
    m = to_trimesh(res.outsole, res.params.mesh_tolerance)
    m.unmerge_vertices()
    c = m.triangles_center
    Lu = res.params.lug_depth
    zr = res.rocker.z(c[:, 0])
    colors = np.tile(np.array(MATERIAL_RGBA["rubber"], np.uint8), (len(c), 1))
    colors[c[:, 2] < zr + Lu - 0.05] = MATERIAL_RGBA["lug"]  # below the base underside = lugs
    zones = [
        (z.material, np.asarray(z.polygon)) for z in spec.material_zones if len(z.polygon) >= 3
    ]
    base_face = np.abs(c[:, 2] - (zr + Lu)) < 0.6
    for mat, poly in zones:
        rgba = MATERIAL_RGBA.get(mat, (180, 120, 220, 255))
        lo, hi = poly.min(axis=0), poly.max(axis=0)
        cand = np.nonzero(
            base_face
            & (c[:, 0] >= lo[0])
            & (c[:, 0] <= hi[0])
            & (c[:, 1] >= lo[1])
            & (c[:, 1] <= hi[1])
        )[0]
        for i in cand:
            if point_in_poly(poly, c[i, :2]):
                colors[i] = rgba
    if res.logo_poly is not None:
        poly = res.logo_poly
        lo, hi = poly.min(axis=0), poly.max(axis=0)
        cand = np.nonzero(
            (c[:, 0] >= lo[0])
            & (c[:, 0] <= hi[0])
            & (c[:, 1] >= lo[1])
            & (c[:, 1] <= hi[1])
            & (c[:, 2] < zr + Lu + 1.0)
        )[0]
        for i in cand:
            if point_in_poly(poly, c[i, :2]):
                colors[i] = MATERIAL_RGBA["logo"]
    m.visual.face_colors = colors
    return m


def write_meshes(res: BuildResult, spec, outdir: Path) -> dict[str, Path]:
    plain = to_trimesh(res.outsole, res.params.mesh_tolerance)
    stl = outdir / "outsole.stl"
    plain.export(stl)
    col = colored_mesh(res, spec)
    glb = outdir / "outsole.glb"
    # two nodes so viewers can toggle lugs: "base" (slab + zones + logo) and "lugs"
    is_lug = np.all(col.visual.face_colors == np.array(MATERIAL_RGBA["lug"], np.uint8), axis=1)
    nodes = {}
    if (~is_lug).any():
        nodes["base"] = col.submesh([np.nonzero(~is_lug)[0]], append=True)
    if is_lug.any():
        nodes["lugs"] = col.submesh([np.nonzero(is_lug)[0]], append=True)
    trimesh.Scene(nodes or {"outsole": col}).export(glb)
    return {"stl": stl, "glb": glb, "_mesh": plain, "_colored": col}


def render_thumbnail(mesh: trimesh.Trimesh, view: str = "bottom", size=(900, 420)) -> np.ndarray:
    """Flat-shaded painter's-algorithm render (no GPU needed)."""
    W, H = size
    v = mesh.vertices.copy()
    if view == "bottom":  # looking up at the tread, toe to the right
        R = np.array([[1, 0, 0], [0, -1, 0], [0, 0, -1]], float)
    elif view == "side":
        R = np.array([[1, 0, 0], [0, 0, 1], [0, -1, 0]], float)
    else:  # iso from below-front
        a, b = np.radians(-35), np.radians(25)
        Rx = np.array([[1, 0, 0], [0, np.cos(a), -np.sin(a)], [0, np.sin(a), np.cos(a)]])
        Rz = np.array([[np.cos(b), -np.sin(b), 0], [np.sin(b), np.cos(b), 0], [0, 0, 1]])
        R = Rx @ Rz @ np.array([[1, 0, 0], [0, -1, 0], [0, 0, -1]], float)
    p = v @ R.T
    lo, hi = p[:, :2].min(axis=0), p[:, :2].max(axis=0)
    s = 0.92 * min(W / max(hi[0] - lo[0], 1e-6), H / max(hi[1] - lo[1], 1e-6))
    xy = (p[:, :2] - (lo + hi) / 2) * s + [W / 2, H / 2]
    xy[:, 1] = H - xy[:, 1]
    img = np.full((H, W, 3), 255, np.uint8)
    faces = mesh.faces
    n = mesh.face_normals @ R.T
    depth = p[faces, 2].mean(axis=1)
    light = np.array([0.3, 0.4, 0.86])
    shade = np.clip(np.abs(n @ light), 0.15, 1.0)
    fc = (
        mesh.visual.face_colors[:, :3].astype(float)
        if mesh.visual.kind == "face"
        else np.full((len(faces), 3), 150.0)
    )
    for i in np.argsort(depth):
        tri = xy[faces[i]].round().astype(np.int32)
        col = (fc[i] * (0.35 + 0.65 * shade[i]))[::-1]
        cv2.fillConvexPoly(img, tri, tuple(int(x) for x in col), lineType=cv2.LINE_AA)
    return img
