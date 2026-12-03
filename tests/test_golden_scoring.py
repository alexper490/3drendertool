"""Golden scoring logic and callout parsing, on hand-made examples."""

import pytest

from sole2cad.eval import score_callouts, summarize
from sole2cad.extract import callouts as co
from sole2cad.spec import Callout, Spec


def _callout(i, text):
    p = co.parse(text)
    path, status = co.resolve(p, text, None)
    return Callout(
        id=f"c{i}",
        raw_text=text,
        source_file="x",
        bbox=[0, 0, 1, 1],
        parsed=p,
        resolved_to=path,
        status=status,
    )


def test_scoring_matches_garbled_ocr():
    spec = Spec(
        callouts=[
            _callout(0, "2mm base thickness"),
            _callout(1, "'4nvn lug depth"),
            _callout(2, "Exposed EFVA"),
        ]
    )
    golden = {
        "callouts": [
            {
                "text": "2mm base thickness",
                "value": 2.0,
                "resolves_to": "thicknesses.base_thickness",
            },
            {"text": "4mm lug depth", "value": 4.0, "resolves_to": "thicknesses.lug_depth"},
            {"text": "Exposed EVA", "material": "eva_exposed"},
            {"text": "TPU", "material": "tpu"},
        ]
    }
    rows = score_callouts(spec, golden)
    s = summarize(rows)
    assert s["captured_as_text"] == 3
    assert s["values_correct"] == 2
    assert rows[1].resolve_ok and rows[2].resolve_ok
    assert rows[3].found_text is None


@pytest.mark.parametrize(
    "text,value,path",
    [
        ("2mm base thickness", 2.0, "thicknesses.base_thickness"),
        ("3mm shank lugs", 3.0, "thicknesses.shank_lug_depth"),
        ("4nvn lug depth", 4.0, "thicknesses.lug_depth"),
        ("-1mm (TYP)", -1.0, "thicknesses.recess_depth"),
        ("1mm (TYP)", 1.0, "thicknesses.typical_feature_size"),
        ("FLAIR OUT 3MM", 3.0, "thicknesses.flare_out"),
        ("1.5mm base", 1.5, "thicknesses.base_thickness"),
        ("5mm lug", 5.0, "thicknesses.lug_depth"),
    ],
)
def test_parse_and_resolve(text, value, path):
    p = co.parse(text)
    assert p.value == value
    assert co.resolve(p, text, None)[0] == path


def test_meta_and_materials():
    assert co.resolve(co.parse("Topline 200L"), "Topline 200L", None)[0] == "meta.topline"
    assert co.extract_meta_text("K7654321 last")["last_code"] == "K7654321"
    assert co.resolve(co.parse("SIZE 8 LOGO"), "SIZE 8 LOGO", None) == ("meta.size", "ambiguous")
    assert co.parse("Exposed EVA").material == "eva_exposed"
    assert co.parse("TPU").material == "tpu"
    assert co.parse("Section AA").section_label == "AA"
