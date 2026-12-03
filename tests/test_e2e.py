"""Browser end-to-end test of the web app on the synthetic drawing:
upload -> extract -> fix one value -> set scale -> build -> download zip -> check the .3dm.

Runs the real server (uvicorn on 127.0.0.1, temp projects dir) and drives the built
frontend (web/dist) with Playwright. Uses the installed Edge or Chrome, so no browser
download is needed; skipped when neither the build nor a browser is available.
"""

import json
import socket
import threading
import time
import zipfile
from pathlib import Path

import pytest

DIST = Path(__file__).resolve().parents[1] / "web" / "dist"
pw = pytest.importorskip("playwright.sync_api")

pytestmark = pytest.mark.skipif(
    not (DIST / "index.html").exists(), reason="web/dist not built (cd web; npm run build)"
)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture()
def server(tmp_path):
    import uvicorn

    from sole2cad.api import create_app

    port = _free_port()
    app = create_app(tmp_path / "projects", web_dist=DIST)
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    th = threading.Thread(target=srv.run, daemon=True)
    th.start()
    t0 = time.time()
    while not srv.started:
        if time.time() - t0 > 30:
            raise TimeoutError("server did not start")
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}", tmp_path / "projects"
    srv.should_exit = True
    th.join(10)


@pytest.fixture()
def page():
    with pw.sync_playwright() as p:
        browser = None
        for kw in ({"channel": "msedge"}, {"channel": "chrome"}, {}):
            try:
                browser = p.chromium.launch(**kw)
                break
            except Exception:
                continue
        if browser is None:
            pytest.skip("no Chromium-family browser available for Playwright")
        ctx = browser.new_context(accept_downloads=True, viewport={"width": 1400, "height": 900})
        pg = ctx.new_page()
        pg.set_default_timeout(60_000)
        yield pg
        browser.close()


def test_upload_extract_edit_scale_build_download(server, page, synthetic, tmp_path):
    base, projects = server
    _, files, _ = synthetic
    src = files[150]
    tid = page.get_by_test_id

    page.goto(base)
    tid("project-name").fill("e2e synthetic")
    tid("create-project").click()

    # upload
    tid("tab-upload").click()
    tid("file-input").set_input_files(str(src))
    tid("upload").click()
    tid(f"extract-{src.name}").click()

    # extraction lands on the review page with the export gate showing
    tid("tab-review").click()
    gate = tid("required-missing")
    gate.wait_for(timeout=180_000)
    assert "scale" in gate.inner_text()
    tid("build").wait_for()
    assert tid("build").is_disabled()

    # fix one value in the spec table
    box = tid("val-thicknesses.base_thickness")
    box.fill("2.75")
    box.press("Enter")

    # set the scale from a known outsole length (mm)
    tid("scale-size").fill("285")
    tid("scale-size-apply").click()
    page.wait_for_function(
        "() => !document.querySelector('[data-testid=required-missing]')", timeout=60_000
    )

    # build -> preview opens with a valid solid
    tid("build").click()
    page.get_by_text("Valid closed solid").wait_for(timeout=300_000)

    # download the zip from the export page
    tid("tab-export").click()
    with page.expect_download(timeout=120_000) as dl:
        tid("download-zip").click()
    zpath = tmp_path / "bundle.zip"
    dl.value.save_as(zpath)

    zf = zipfile.ZipFile(zpath)
    names = set(zf.namelist())
    for need in (
        "sole2cad.3dm",
        "outsole.step",
        "sole2cad.dxf",
        "outsole.glb",
        "build_in_rhino.py",
        "export_report.html",
    ):
        assert any(n.endswith(need) for n in names), (need, sorted(names))

    # the .3dm opens with rhino3dm and carries the edited value + the scale
    import rhino3dm

    m = rhino3dm.File3dm.FromByteArray(
        zf.read(next(n for n in names if n.endswith("sole2cad.3dm")))
    )
    assert m is not None and len(m.Objects) > 0
    assert json.loads(m.Strings["sole2cad.build_params"])["base_thickness"] == 2.75

    # outline length in the .3dm follows the 285 mm scale
    xs = [
        o.Geometry.GetBoundingBox().Max.X - o.Geometry.GetBoundingBox().Min.X
        for o in m.Objects
        if (o.Attributes.Name or "").startswith("outline_")
    ]
    assert xs and max(xs) == pytest.approx(285, abs=1.0)
    # project data is only under the temp projects dir
    assert any(projects.iterdir())
