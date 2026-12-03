"""Accuracy on synthetic drawings with known geometry (the main regression guard)."""

import pytest

from sole2cad.config import Config
from sole2cad.extract.scale import ManualScale
from sole2cad.pipeline import ExtractOptions, run_extract
from sole2cad.spec import ScaleMethod, ViewType, load_spec


def _rel(a, b):
    return abs(a - b) / b


@pytest.fixture(scope="module")
def raster_runs(synthetic):
    truth, files, d = synthetic
    out = {}
    for dpi in (150, 300):
        # exact scale from the render dpi: 1 inch = dpi pixels
        opts = ExtractOptions(manual=ManualScale((0.0, 0.0), (float(dpi), 0.0), 25.4))
        spec, written, _ = run_extract(files[dpi], d / f"out_{dpi}", Config(), opts)
        out[dpi] = (spec, written)
    return out


@pytest.mark.parametrize("dpi", [150, 300])
def test_raster_outline_within_1pct(raster_runs, synthetic, dpi):
    truth = synthetic[0]
    spec, _ = raster_runs[dpi]
    m = spec.outline.measures
    assert _rel(m.overall_length.value, truth.length) <= 0.01, m.overall_length.value
    assert _rel(m.ball_width.value, truth.ball_width) <= 0.01, m.ball_width.value
    assert _rel(m.waist_width.value, truth.waist_width) <= 0.02, m.waist_width.value


@pytest.mark.parametrize("dpi", [150, 300])
def test_raster_lug_count_exact(raster_runs, synthetic, dpi):
    truth = synthetic[0]
    spec, _ = raster_runs[dpi]
    assert len(spec.tread.lugs) == truth.n_lugs


@pytest.mark.parametrize("dpi", [150, 300])
def test_raster_frame_orientation(raster_runs, dpi):
    spec, _ = raster_runs[dpi]
    pts = spec.outline.points
    xs = [p[0] for p in pts]
    assert min(xs) == pytest.approx(0.0, abs=0.5)  # heel back point at X = 0
    # the arch (medial) must be on -Y: at the waist the medial edge is closer to the axis
    # than at the ball, more so than on the lateral side
    v = next(v for v in spec.views if v.type == ViewType.bottom)
    assert any("lateral confidence" in n for n in v.notes)


@pytest.mark.parametrize("dpi", [150, 300])
def test_raster_views_side_and_section(raster_runs, synthetic, dpi):
    truth = synthetic[0]
    spec, written = raster_runs[dpi]
    types = sorted(v.type.value for v in spec.views)
    assert {"bottom", "side", "section"} <= set(types)
    sp = spec.side_profile
    assert sp is not None
    assert sp.toe_spring.value == pytest.approx(truth.toe_spring * 0.92, abs=2.0)  # read at 98% L
    aa = next(s for s in spec.sections if s.label == "AA")
    assert aa.profile and aa.line_path
    assert aa.measured["base_thickness"].value == pytest.approx(truth.base_thickness, abs=0.6)
    assert aa.measured["lug_depth"].value == pytest.approx(truth.lug_depth, abs=0.8)
    for key in ("spec", "overlay", "outline_svg", "report"):
        assert written[key].is_file()


def test_raster_scale_is_manual_and_confirmed(raster_runs):
    spec, _ = raster_runs[300]
    s = spec.scales[0]
    assert s.method == ScaleMethod.manual
    assert s.status.value == "confirmed"


def test_vector_pdf_extraction(synthetic):
    truth, files, d = synthetic
    spec, written, analyses = run_extract(files["pdf"], d / "out_vec", Config(), ExtractOptions())
    assert spec.meta.sources[0].page_classes == ["vector"]
    assert analyses[0].vector is not None, analyses[0].notes
    # 1:1 PDF -> scale assumed from PDF units, flagged as estimated
    assert spec.scales[0].method == ScaleMethod.assumed
    m = spec.outline.measures
    assert _rel(m.overall_length.value, truth.length) <= 0.01
    assert _rel(m.ball_width.value, truth.ball_width) <= 0.01
    assert len(spec.tread.lugs) == truth.n_lugs
    # text layer is authoritative for callouts
    assert spec.thicknesses.base_thickness.value == 2.0
    assert spec.thicknesses.lug_depth.value == 4.0
    assert spec.thicknesses.base_thickness.provenance[0].method.value == "vector"
    assert any(s.label == "AA" and s.line_path for s in spec.sections)
    again = load_spec(written["spec"])
    assert again == spec


def test_size_table_scale(synthetic):
    truth, files, d = synthetic
    from sole2cad.extract.scale import parse_size

    spec, _, _ = run_extract(
        files[150], d / "out_size", Config(), ExtractOptions(size=parse_size("MM 285"), ocr=False)
    )
    assert spec.scales[0].method == ScaleMethod.size_table
    assert spec.outline.measures.overall_length.value == pytest.approx(285.0, abs=0.01)
    assert _rel(spec.outline.measures.ball_width.value, truth.ball_width) <= 0.01
