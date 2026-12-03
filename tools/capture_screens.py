"""Capture README screenshots of the web app on the SYNTHETIC drawing (never client files).

    .venv\\Scripts\\python.exe tools\\capture_screens.py      # writes docs/img/*.png

Starts its own server on a free port with a temporary projects folder.
"""

from __future__ import annotations

import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests" / "fixtures"))

import synth  # noqa: E402
import uvicorn  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

from sole2cad.api import create_app  # noqa: E402

OUT = ROOT / "docs" / "img"


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="sole2cad_shots_"))
    pdf = tmp / "synthetic_outsole.pdf"
    synth.make_pdf(pdf)
    png = synth.rasterize(pdf, tmp / "synthetic_outsole.png", 150)

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    srv = uvicorn.Server(
        uvicorn.Config(
            create_app(tmp / "projects"), host="127.0.0.1", port=port, log_level="warning"
        )
    )
    threading.Thread(target=srv.run, daemon=True).start()
    while not srv.started:
        time.sleep(0.05)
    base = f"http://127.0.0.1:{port}"

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge")
        pg = browser.new_context(
            viewport={"width": 1440, "height": 860}, color_scheme="light"
        ).new_page()
        pg.set_default_timeout(300_000)
        t = pg.get_by_test_id
        pg.goto(base)
        t("project-name").fill("Synthetic demo")
        t("create-project").click()
        t("tab-upload").click()
        t("file-input").set_input_files(str(png))
        t("upload").click()
        t(f"extract-{png.name}").wait_for()
        pg.screenshot(path=str(OUT / "1_upload.png"))
        t(f"extract-{png.name}").click()
        t("tab-review").click()
        t("required-missing").wait_for()
        t("val-thicknesses.base_thickness").fill("3")
        t("val-thicknesses.base_thickness").press("Enter")
        t("scale-size").fill("285")
        t("scale-size-apply").click()
        pg.wait_for_function("() => !document.querySelector('[data-testid=required-missing]')")
        pg.wait_for_timeout(500)
        pg.screenshot(path=str(OUT / "2_review.png"))
        t("build").click()
        pg.get_by_text("Valid closed solid").wait_for()
        pg.wait_for_timeout(2500)
        pg.screenshot(path=str(OUT / "3_preview.png"))
        t("tab-export").click()
        pg.wait_for_timeout(500)
        pg.screenshot(path=str(OUT / "4_export.png"))
        browser.close()
    srv.should_exit = True
    print("wrote", sorted(x.name for x in OUT.glob("*.png")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
