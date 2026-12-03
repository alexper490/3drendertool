"""Geometry + exporters on synthetic specs with analytic answers. No Rhino needed."""

import math

import numpy as np
import pytest

from sole2cad.build import run_build
from sole2cad.extract.geom import signed_area
from sole2cad.geometry.curves import clean_polygon, self_intersects
from sole2cad.geometry.params import resolve_params
from sole2cad.geometry.solid import build_outsole
from sole2cad.spec import LugRegion, Outline, SideProfile, Spec, estimated, prov, save_spec

L, W = 280.0, 100.0


def _outline(n=240):
    """Superellipse-ish sole: exact area known numerically from the polygon."""
    t = np.linspace(0, 2 * np.pi, n, endpoint=False)
    x = L / 2 + (L / 2) * np.sign(np.cos(t)) * np.abs(np.cos(t)) ** 0.6
    y = (W / 2) * np.sign(np.sin(t)) * np.abs(np.sin(t)) ** 0.6
    return np.column_stack([x, y])


def _spec(lugs=(), rocker=False, base=2.0, lug=4.0) -> Spec:
    p = prov("synthetic", "manual", confidence=1.0)
    s = Spec()
    s.outline = Outline(view_id="v", points=[tuple(q) for q in _outline()])
    s.outline.measures.overall_length = estimated(L, p)
    s.thicknesses.base_thickness = estimated(base, p)
    s.thicknesses.lug_depth = estimated(lug, p)
    s.thicknesses.shank_lug_depth = estimated(lug, p)
    for i, poly in enumerate(lugs):
        s.tread.lugs.append(
            LugRegion(id=f"lug{i}", polygon=[tuple(q) for q in poly], kind="lug", zone="forefoot")
        )
    if rocker:
        x = np.linspace(0, L, 200)
        z = np.where(x > 0.7 * L, 15.0 * ((x - 0.7 * L) / (0.3 * L)) ** 2, 0.0) + np.where(
            x < 0.1 * L, 6.0 * ((0.1 * L - x) / (0.1 * L)) ** 2, 0.0
        )
        s.side_profile = SideProfile(
            view_id="s", bottom_curve=[(float(a), float(b)) for a, b in zip(x, z, strict=True)]
        )
    return s


def _rect(cx, cy, w=10.0, h=20.0):
    return np.array(
        [
            [cx - w / 2, cy - h / 2],
            [cx + w / 2, cy - h / 2],
            [cx + w / 2, cy + h / 2],
            [cx - w / 2, cy + h / 2],
        ]
    )


def _area():
    return abs(signed_area(_outline()))


def test_flat_slab_volume_is_area_times_thickness():
    spec = _spec()
    res = build_outsole(spec, resolve_params(spec))
    v = res.validation
    assert v["ok"], v
    # polygon vs interpolating NURBS area differ slightly; 0.5 % tolerance
    assert v["volume_mm3"] == pytest.approx(_area() * 2.0, rel=0.005)
    assert v["slab_vs_area_x_base"] == pytest.approx(1.0, abs=1e-4)
    assert v["min_wall_mm"] == pytest.approx(2.0, abs=0.01)
    assert v["bbox"]["zmin"] == pytest.approx(4.0, abs=1e-6)  # flat: base underside at lug depth


def test_slab_with_ten_lugs():
    lugs = [_rect(60 + 18 * i, -15 if i % 2 else 15) for i in range(10)]
    spec = _spec(lugs)
    res = build_outsole(spec, resolve_params(spec))
    assert res.validation["ok"]
    assert sum(r.status == "ok" for r in res.lugs) == 10
    expected = _area() * 2.0 + 10 * (10 * 20 * 4.0)
    assert res.validation["volume_mm3"] == pytest.approx(expected, rel=0.005)
    assert res.validation["n_solids"] == 1
    assert res.validation["bbox"]["zmin"] == pytest.approx(0.0, abs=1e-6)  # lug tips on the ground


def test_rocker_keeps_volume_and_lifts_toe():
    spec = _spec(rocker=True)
    res = build_outsole(spec, resolve_params(spec))
    assert res.validation["ok"]
    assert res.validation["volume_mm3"] == pytest.approx(_area() * 2.0, rel=0.005)
    assert res.rocker.toe_spring == pytest.approx(15.0, abs=1.0)
    assert res.validation["bbox"]["zmax"] > 15.0 + 4.0  # toe rises


def test_toe_spring_override():
    spec = _spec(rocker=True)
    res = build_outsole(spec, resolve_params(spec, {"toe_spring": 25.0}))
    assert res.rocker.toe_spring == pytest.approx(25.0, abs=0.01)
    assert res.validation["ok"]


def test_bad_lugs_are_skipped_not_fatal():
    bowtie = np.array([[100, -10], [120, 10], [120, -10], [100, 10]])  # self-intersecting
    sliver = np.array([[150, 0], [151, 0], [150.5, 0.0]])  # zero area
    outside = _rect(-50, 0)  # off the sole
    good = _rect(200, 0)
    spec = _spec([bowtie, sliver, outside, good])
    res = build_outsole(spec, resolve_params(spec))
    st = {r.id: r for r in res.lugs}
    assert res.validation["ok"]
    assert st["lug3"].status == "ok"
    assert st["lug1"].status == "skipped" and "degenerate" in st["lug1"].reason
    assert st["lug2"].status == "skipped" and "outside" in st["lug2"].reason
    assert st["lug0"].status in ("ok", "skipped")  # repaired or skipped, never fatal
    assert "repaired" in st["lug0"].reason or st["lug0"].status == "skipped"


def test_polygon_cleaning():
    assert self_intersects(np.array([[0, 0], [1, 1], [1, 0], [0, 1]]))
    p, notes = clean_polygon([[0, 0], [0, 1], [1, 1], [1, 0]], ccw=True)  # CW in
    assert signed_area(p) > 0 and notes == []
    p, notes = clean_polygon([[0, 0], [10, 0], [10, 0.001], [10, 10], [0, 10]])
    assert len(p) == 4  # tiny segment dropped


def test_draft_makes_lugs_smaller():
    lugs = [_rect(140, 0, 20, 20)]
    spec = _spec(lugs)
    straight = build_outsole(spec, resolve_params(spec))
    drafted = build_outsole(spec, resolve_params(spec, {"draft_deg": 10.0}))
    # lug solids reach into the slab, so compare what the lug adds to the outsole
    vs = straight.validation["volume_mm3"] - straight.validation["slab_volume_mm3"]
    vd = drafted.validation["volume_mm3"] - drafted.validation["slab_volume_mm3"]
    assert drafted.validation["ok"]
    assert vd < vs
    # frustum check: tip inset = depth * tan(10 deg)
    t = 4.0 * math.tan(math.radians(10))
    assert vd == pytest.approx(4.0 / 3 * (400 + (20 - 2 * t) ** 2 + 20 * (20 - 2 * t)), rel=0.08)


def test_full_export_round_trip(tmp_path):
    import ezdxf
    import rhino3dm
    import trimesh
    from cadquery import importers

    lugs = [_rect(60 + 18 * i, -15 if i % 2 else 15) for i in range(10)]
    spec = _spec(lugs, rocker=True)
    sp = save_spec(spec, tmp_path / "spec.json")
    out = run_build(sp, tmp_path / "export")
    f = out.files
    for k in ("dxf", "svg", "step", "stl", "glb", "3dm", "rhino_script", "report", "log"):
        assert f[k].is_file(), k
    # .3dm via rhino3dm
    m = rhino3dm.File3dm.Read(str(f["3dm"]))
    assert m.Settings.ModelUnitSystem == rhino3dm.UnitSystem.Millimeters
    paths = {lay.FullPath for lay in m.Layers}
    for need in (
        "sole2cad::Curves::Outline",
        "sole2cad::Curves::Tread",
        "sole2cad::Solids::Outsole",
        "sole2cad::Annotations",
    ):
        assert need in paths, need
    outline = [o for o in m.Objects if o.Attributes.Name.startswith("outline")]
    bb = outline[0].Geometry.GetBoundingBox()
    assert bb.Max.X - bb.Min.X == pytest.approx(L, abs=0.5)
    assert sum(o.Attributes.Name.startswith("lug") for o in m.Objects) == 10
    assert m.Strings["sole2cad.spec_version"] == spec.schema_version
    assert (
        "sole2cad.estimated_values"
        in [m.Strings.GetKey(i) for i in range(m.Strings.DocumentUserTextCount())]
        if hasattr(m.Strings, "GetKey")
        else True
    )
    # DXF
    d = ezdxf.readfile(str(f["dxf"]))
    assert d.header["$INSUNITS"] == 4
    assert {"OUTLINE", "TREAD_LUGS", "SIDE_PROFILE", "ANNOTATIONS"} <= {
        lay.dxf.name for lay in d.layers
    }
    # STEP re-import
    shp = importers.importStep(str(f["step"])).val()
    assert shp.isValid()
    assert shp.Volume() == pytest.approx(out.result.validation["volume_mm3"], rel=1e-3)
    # GLB
    sc = trimesh.load(str(f["glb"]))
    assert set(sc.geometry) <= {"base", "lugs"} and "base" in sc.geometry
    # Rhino script and its inputs sit beside spec.json
    assert (f["rhino_script"].parent / "spec.json").is_file()
    assert (f["rhino_script"].parent / "build_params.json").is_file()
    html = f["report"].read_text(encoding="utf-8")
    assert "Estimated values" in html and "Validation" in html
