import json

from sole2cad.cli import main


def test_cli_schema(tmp_path):
    out = tmp_path / "schema.json"
    assert main(["schema", "-o", str(out)]) == 0
    assert "SpecValue" in json.loads(out.read_text())["$defs"]


def test_cli_ingest_extract_show(synthetic, tmp_path, capsys):
    _, files, _ = synthetic
    out = tmp_path / "out"
    assert main(["ingest", str(files[150]), "-o", str(out)]) == 0
    assert (out / "ingest.json").is_file()
    assert (
        main(["extract", str(files[150]), "-o", str(out), "--size", "MM 285", "--no-ocr", "-q"])
        == 0
    )
    for name in ("spec.json", "outline.svg", "overlay.png", "report.txt"):
        assert (out / name).is_file(), name
    assert (out / "debug" / "03_outline.svg").is_file()
    assert main(["show", str(out)]) == 0
    assert "OUTLINE (plan, mm)" in capsys.readouterr().out
