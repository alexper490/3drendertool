# sole2cad

Turns footwear outsole tech packs and sketches into a verified design spec (`spec.json`) and CAD starting geometry for Rhino. Everything runs on your computer.

You drop in a drawing (PDF tech pack, TIF/PNG/JPG sketch or photo). sole2cad finds the outline, lugs, section views, side profile and callouts. You check and correct them in the browser, then download Rhino-ready files: a `.3dm`, a STEP solid, DXF/SVG curves, STL/GLB meshes, and a Python script that builds editable NURBS geometry in Rhino.

| Upload | Review & correct |
|---|---|
| ![upload](docs/img/1_upload.png) | ![review](docs/img/2_review.png) |
| **3D preview** | **Export** |
| ![preview](docs/img/3_preview.png) | ![export](docs/img/4_export.png) |

*(Screenshots use the synthetic test drawing, never client files.)*

**Status:** Milestones 0–7 are done.
* Extraction: [docs/EXTRACTION.md](docs/EXTRACTION.md)
* Geometry: [docs/GEOMETRY.md](docs/GEOMETRY.md)
* Rhino: [docs/RHINO.md](docs/RHINO.md)
* Measured accuracy on real drawings: [docs/ACCURACY.md](docs/ACCURACY.md)

## Quick start (Windows, PowerShell)

Install the prerequisites once:

```powershell
winget install --id astral-sh.uv -e
```

```powershell
winget install --id UB-Mannheim.TesseractOCR -e
```

```powershell
winget install --id OpenJS.NodeJS.LTS -e
```

Then, from the project folder:

```powershell
.\start.ps1
```

On the first run, `start.ps1` does three things:
* creates the Python environment (`uv sync`; uv brings its own Python 3.12);
* builds the web app (`web\dist`) if it is missing;
* starts the server on **http://127.0.0.1:8765** and opens your browser. Nothing is saved: stopping the server deletes that session's uploads and results.

Later runs start in a few seconds. Options: `-Port 9000`, `-Rebuild` (fresh frontend build), `-NoBrowser`.

If PowerShell blocks the script, use `powershell -ExecutionPolicy Bypass -File .\start.ps1`. Rhino 8 or 9 is optional: it is only needed for the "Verify in Rhino" button and for opening the results.

Something not working? `powershell -ExecutionPolicy Bypass -File .\doctor.ps1` lists what's missing and the exact fix (macOS/Linux: `bash ./doctor.sh`). On a Mac, start with `bash ./start.sh`.

### Share it with someone (recommended)

Build a zip you can email or put on a drive:

```powershell
powershell -ExecutionPolicy Bypass -File tools\make_package.ps1
```

* **Output:** `dist\sole2cad-<date>.zip`.
* **What's in it:** only the files tracked in git (never `samples/` or `outputs/`) plus the prebuilt web app, so recipients don't need Node.js.
* **How recipients use it:** they unzip it and either follow `START HERE.txt`, or open the folder in **Claude Code or Cursor** and say *"set this project up and get it running for me"*. The assistant reads `AGENTS.md` (`CLAUDE.md` points to it): it runs the doctor, asks before installing anything, starts the app, and walks them through a first project.
* **Everything runs on their own computer.** No server or account is needed.

### Put it online (shareable link)

The website can run on Vercel, with the engine on a container host (Render, Railway or Fly.io) built from the included `Dockerfile`. Each browser tab sees only its own files, nothing is kept (sessions expire after 2 h idle), and an optional access code gates it. Step-by-step: [docs/DEPLOY.md](docs/DEPLOY.md).

## Using the web app

1. **Projects:** create a project. **Nothing is saved between runs:** uploads and results live in a temporary session folder that is deleted when the server stops (Ctrl+C; if the window is closed instead, the leftovers are deleted the next time the server starts). Drag in the tech packs again for each new session, and **download your zip before closing**. To keep projects instead, run `uv run sole2cad serve --projects outputs\projects`.
2. **Upload:** drop files. Each file has a *confidential* checkbox. Files that match `confidential_patterns` (default `*confidential*`, checked on the name and PDF metadata) are flagged automatically and can't be un-flagged. To add your own patterns (for example a client's project name), put `confidential_patterns = ["*confidential*", "ProjectX*"]` in a `sole2cad.local.toml` file in the project folder. That file is git-ignored, so the names never end up in the repo. Enter the shoe size if you know it (e.g. `US M 9`), then press **Extract**.
3. **Review & correct:** the drawing with the extracted overlay on top.
   * Toggle layers with keys `1`–`8`: outline, lugs, regions, section lines, side profile, material zones, callouts, logo.
   * Drag outline handles, add lugs with the polygon tool (`P`), select and delete or reassign shapes, and set the scale with two clicks and a known distance (`S`).
   * Undo/redo with `Ctrl+Z` / `Ctrl+Y` and save with `Ctrl+S`.
   * The **Spec values** table lists every value with a status badge (confirmed / estimated / missing), its confidence, and where it came from. Click the source to highlight that spot on the drawing. Typing a value marks it confirmed (manual). "missing only" filters the list.
   * Export is blocked only when the outline, the scale or the base thickness is missing. A red banner says which.
   * **Estimate missing dimensions** fills every missing value so you can build without typing each number:
     * It uses, in order: a measurement on the drawing (section profile, side-view curves), a value derived from others (shank lugs = 0.75 × lug depth; base ≈ half the lug depth; lug depth from lug size), or a typical outsole value. If no scale is set, it also sets one from the size (US M 9 by default).
     * Estimates get an orange *estimated* badge, source `estimate`, and a note saying how each was obtained. They also appear in the export report.
     * It never changes values you typed or values read from the drawing. Press it again after editing and the estimates follow your edits.
4. **Build 3D + exports**, then **3D preview:** orbit the solid, toggle lugs and material colours, and drag a section plane along X to check thicknesses.
5. **Export:** press **Open in Rhino** to open the whole project in your installed Rhino 8/9. It opens the .3dm (trace image, curves, mesh preview) and runs the build script so the editable NURBS solid appears too. The files are copied to `Documents\sole2cad\<project>_<time>` so they survive the temporary session. Or choose formats, download a zip, open the HTML report, or press **Verify in Rhino**. The page includes a short "how to open in Rhino" guide (more in [docs/RHINO.md](docs/RHINO.md)).

### Optional: AI callout reading (off by default)

Handwritten callouts that local OCR can't read can be sent to Claude (Anthropic API) as **small crops around each callout, never the whole page**. All of the following must be true:

* `ANTHROPIC_API_KEY` is set in the shell that runs the server. The key is never stored in the repo or sent to the browser.
* The project toggle **Callouts & AI → enable** is on (it is off by default).
* You confirm a dialog for that file. It shows how many crops will be sent and where.
* The file is **not confidential**. The backend refuses confidential files (flagged by you, or matching `confidential_patterns` by name or PDF metadata) before anything else happens, even with the toggle on. A unit test proves this: `tests/test_api.py::test_confidential_file_never_sent_even_with_ai_on`.

Readings come back as **estimated** values with method `llm` and never overwrite confirmed values. Every send is logged in the project's `ai_log.jsonl` (file, crop count, time).

## Command line (same engine)

```powershell
uv run sole2cad extract samples/my_sole.png --size "US M 9" -o outputs/my_sole
```

```powershell
uv run sole2cad build outputs/my_sole/spec.json
```

```powershell
uv run sole2cad verify-rhino outputs/my_sole/export
```

```powershell
uv run sole2cad serve --port 8765
```

Useful options:
* `build`: `--base`, `--lug-depth`, `--shank-lug-depth`, `--draft`, `--toe-spring`, `--heel-lift`, `--wall-height`, `--edge-margin`, `--regions-as-lugs`.
* `extract`: `--scale-points x1,y1,x2,y2 --scale-mm D` for a manual scale.

Other commands:
* `sole2cad show <outdir>` prints the extraction report.
* `sole2cad score <outdir>` compares callouts against your golden values in `samples/golden.json` (git-ignored; `--golden` for another file).
* `sole2cad schema` writes the spec JSON Schema.

## Tests

```powershell
uv run pytest -m "not slow"
```

This covers:
* unit and pipeline tests on a synthetic drawing;
* the web API, including the AI confidentiality block;
* a browser end-to-end test (`tests/test_e2e.py`): Playwright drives the built app through installed Edge or Chrome. It goes upload → extract → fix a value → set scale → build → download zip, then checks that the `.3dm` reads with rhino3dm and carries the edited value.

To run the app flow on every drawing in your local `samples/` folder and verify each result in Rhino (confidential files run locally and print only pass/fail flags):

```powershell
uv run python tools/sample_flows.py
```

## Confidentiality

* `samples/` (your drawings), `outputs/` (everything derived from them) and `sole2cad.local.toml` are **git-ignored**.
* The server listens on **127.0.0.1 only** and rejects requests that arrive with any other Host header.
* No feature sends data anywhere unless you turn on the AI reader for a project and confirm each file. Confidential files can never be sent (see above).
* Files matching `confidential_patterns` are marked confidential in the spec, the report and the `.3dm` document notes.
* Rhino verification uses the local Rhino install only.
* README screenshots and test fixtures are synthetic.

## Limitations (honest list)

* **Scale:** a drawing without a scale bar or dimensioned length gets its scale from the shoe size (a typical length for that size, about ±3%) or from a two-point measurement you enter. Treat the size-based scale as approximate.
* **Thickness and depth values** come from callouts. When a drawing has none (e.g. a bare sketch), you must type at least the base thickness. Other depths use documented defaults and are listed as estimated in the report.
* **OCR** of handwriting is weak. Printed callouts read well, but handwritten numbers often need typing in, or the optional AI reader.
* **The 3D solid** is a parametric approximation: outline prism ∩ rocker band, plus lugs extruded with draft. Sidewall wrap, siping, textures and logo relief are not modelled. Wall/sidewall geometry comes from section views when they exist.
* **The solid is finely faceted** (a polygonal outline and band) because exact B-spline booleans in OpenCascade gave wrong volumes. The Rhino build script produces true NURBS curves and a NURBS solid inside Rhino.
* **Side-profile → plan alignment** uses the heel/toe extremes. Ground tilt in the drawing isn't corrected.
* **Windows only** for `start.ps1` and the Rhino automation. The Python package itself is cross-platform.

## 5-minute demo script

Uses the synthetic drawing, which is safe to show anyone. Regenerate it with `uv run pytest tests/test_e2e.py`, or use your own non-confidential sketch.

1. **(0:00)** Run `.\start.ps1`. The browser opens on *Projects*. Point out "Everything stays on this computer".
2. **(0:30)** Create project "Demo" → **Upload**, drop the drawing. Show the confidential checkbox: a file with "confidential" in its name would be auto-flagged and locked.
3. **(1:00)** Press **Extract** (about 3 s). On **Review**, toggle layers `1`–`8`, zoom with the wheel, and point at the green outline, the blue lugs and the side profile.
4. **(2:00)** The red banner reads "Needed before export: scale, base thickness". Type `285` in the size box → **Set scale** (or use the two-point Scale tool). Under "missing only", type a base thickness of `3`; its badge turns *confirmed*. Click a value's *source* link to show the provenance highlight.
5. **(3:00)** Drag an outline handle, then `Ctrl+Z`. Add a lug with `P`. Open **Callouts & AI**: the AI toggle is off by default and explains what it would send.
6. **(3:45)** **Build 3D + exports** (about 10–30 s) → **3D preview**. Orbit, turn lugs off and on, drag the section plane.
7. **(4:30)** **Export**: download the zip, then open `sole2cad.3dm` in Rhino, or run `build_in_rhino.py` in Rhino's Script Editor for editable NURBS. Optionally press **Verify in Rhino**.
