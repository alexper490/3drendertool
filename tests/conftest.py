import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent / "fixtures"))

import synth  # noqa: E402


@pytest.fixture(scope="session")
def synthetic(tmp_path_factory):
    """Synthetic outsole: vector PDF + 150/300 dpi rasters + ground truth."""
    d = tmp_path_factory.mktemp("synthetic")
    truth = synth.make_pdf(d / "synthetic_outsole.pdf")
    files = {"pdf": d / "synthetic_outsole.pdf"}
    for dpi in (150, 300):
        files[dpi] = synth.rasterize(files["pdf"], d / f"synthetic_outsole_{dpi}dpi.png", dpi)
    return truth, files, d
