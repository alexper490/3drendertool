import json

import pytest

from sole2cad.spec import (
    SCHEMA_VERSION,
    Callout,
    LugRegion,
    Method,
    Outline,
    Section,
    SizeSpec,
    SizeSystem,
    Spec,
    Status,
    estimated,
    from_json,
    json_schema,
    load_spec,
    migrate,
    missing,
    prov,
    save_spec,
    to_json,
)


def _sample_spec() -> Spec:
    p = prov("drawing.png", Method.ocr, location=[10, 20, 30, 40], confidence=0.7)
    spec = Spec()
    spec.meta.project_name = "test"
    spec.meta.size = SizeSpec(system=SizeSystem.US_M, value=9, raw="US M 9")
    spec.outline = Outline(view_id="v0", points=[(0, 0), (10, 0), (10, 5), (0, 5)])
    spec.outline.measures.overall_length = estimated(285.0, p, confidence=0.6)
    spec.thicknesses.base_thickness = estimated(2.0, p, raw="2mm base thickness")
    spec.thicknesses.lug_depth = missing(p, raw="4mrn lug")
    spec.tread.lugs.append(LugRegion(id="lug1", polygon=[(1, 1), (2, 1), (2, 2)], kind="lug"))
    spec.sections.append(
        Section(label="AA", orientation="longitudinal", profile=[(0, 0), (1, 0), (1, 1)])
    )
    spec.callouts.append(
        Callout(
            id="c1", raw_text="2mm base thickness", source_file="drawing.png", bbox=[1, 2, 3, 4]
        )
    )
    return spec


def test_round_trip_json(tmp_path):
    spec = _sample_spec()
    path = save_spec(spec, tmp_path / "spec.json")
    again = load_spec(path)
    assert again == spec
    assert from_json(to_json(spec)) == spec


def test_spec_value_statuses():
    spec = _sample_spec()
    assert spec.thicknesses.base_thickness.status == Status.estimated
    assert spec.thicknesses.lug_depth.status == Status.missing
    assert spec.thicknesses.lug_depth.value is None
    assert spec.thicknesses.lug_depth.raw == "4mrn lug"


def test_iter_values_finds_nested():
    paths = dict(_sample_spec().iter_values())
    assert "thicknesses.base_thickness" in paths
    assert "outline.measures.overall_length" in paths
    assert paths["outline.measures.overall_length"].value == 285.0


def test_extra_fields_rejected():
    with pytest.raises(ValueError):
        Spec.model_validate({"schema_version": SCHEMA_VERSION, "bogus": 1})


def test_confidence_bounds():
    from sole2cad.spec import SpecValue

    assert estimated(1.0, confidence=1.5).confidence == 1.0  # helper clips
    with pytest.raises(ValueError):
        SpecValue(value=1.0, confidence=2.0)  # model rejects


def test_json_schema_export_is_valid_json():
    schema = json_schema()
    text = json.dumps(schema)
    assert SCHEMA_VERSION in schema["title"]
    for key in ("SpecValue", "Provenance", "Outline", "Section", "LugRegion"):
        assert key in text


def test_migration_from_old_version():
    old = {"schema_version": "0.9.0", "tread": [{"id": "l1", "polygon": [[0, 0], [1, 0], [1, 1]]}]}
    new = migrate(old)
    assert new["schema_version"] == SCHEMA_VERSION
    spec = Spec.model_validate(new)
    assert spec.tread.lugs[0].id == "l1"


def test_unknown_version_rejected():
    with pytest.raises(ValueError, match="not supported"):
        migrate({"schema_version": "7.0.0"})
