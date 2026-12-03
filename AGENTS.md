# sole2cad — instructions for AI coding assistants (Claude Code, Cursor, Codex, …)

You are helping someone run **sole2cad** on their own computer. It turns footwear outsole tech packs and sketches (PDF, TIFF, PNG, JPG) into a reviewed spec and CAD files for Rhino: .3dm, STEP, DXF, SVG, STL, GLB, plus a Rhino build script. It runs locally as a small web app at http://127.0.0.1:8765. The user is probably a designer or engineer, not a programmer: explain in plain words and keep commands copy-pasteable.

## Ground rules

1. **Everything stays on this computer.** Never upload the user's drawings or outputs anywhere: no pastebins, cloud services, issue trackers or AI vision APIs. Don't open, describe or quote their tech packs unless they ask you to look at a specific file.
2. **Ask before installing software** or changing system settings. Say what you'll install and why, then wait for a yes. Package-manager installs (winget, brew, apt) are the normal way.
3. **Don't edit the code** unless the user asks for a change. Setup problems are almost always missing tools, not bugs.
4. Never commit `samples/`, `outputs/` or user files to git; `.gitignore` already excludes them.

## Onboarding procedure (do this in order)

### 1. Check what's there

* Windows (PowerShell):

```powershell
powershell -ExecutionPolicy Bypass -File .\doctor.ps1
```

* macOS / Linux:

```bash
bash ./doctor.sh
```

It prints one line per requirement (`OK`, `MISSING`, `OPTIONAL`) and a `fix:` command for each problem. It changes nothing. Exit code 0 means ready.

### 2. Fix what's missing

Ask first, then run the `fix:` commands in the order printed:

| Requirement | Needed? | Windows | macOS | Linux |
|---|---|---|---|---|
| **uv** (installs Python 3.12 itself) | **required** | `winget install --id astral-sh.uv -e` | `brew install uv` or `curl -LsSf https://astral.sh/uv/install.sh \| sh` | `curl -LsSf https://astral.sh/uv/install.sh \| sh` |
| Python packages (`.venv`) | **required** | `uv sync` (start script does it) | `uv sync` | `uv sync` |
| Tesseract OCR | optional (reads callout text) | `winget install --id UB-Mannheim.TesseractOCR -e` | `brew install tesseract` | `sudo apt install tesseract-ocr` |
| Node.js | only if `web/dist` is missing | `winget install --id OpenJS.NodeJS.LTS -e` | `brew install node` | distro package |
| Rhino 8/9 | optional, Windows only for the in-app buttons | user installs it | open the files manually | n/a |

After installing uv or Node, the **current terminal won't see it**. Open a new terminal, or on Windows refresh PATH:

```powershell
$env:Path = [Environment]::GetEnvironmentVariable("Path","Machine") + ";" + [Environment]::GetEnvironmentVariable("Path","User")
```

Then run the doctor again until it says READY.

### 3. Start the app

* Windows:

```powershell
powershell -ExecutionPolicy Bypass -File .\start.ps1
```

* macOS / Linux:

```bash
bash ./start.sh
```

* The first run creates the Python environment, which downloads about 500 MB of CAD libraries and takes a few minutes. Run it in the background or with a long timeout, and tell the user it's expected.
* The server keeps running until Ctrl+C, so start it in a separate terminal or as a background process. Don't wait for it to exit.
* To check it's up: `http://127.0.0.1:8765/api/health` returns `{"ok":true}`. Tell the user to open **http://127.0.0.1:8765**. On Windows the script opens the browser itself.
* Another port: `.\start.ps1 -Port 8766` or `./start.sh 8766`.

### 4. Walk the user through a first project

1. **Projects** → type a name → **Create**.
2. **Upload** → drop a tech pack or sketch. Optionally type the shoe size (e.g. `US M 9`) → **Extract** (a few seconds to about 2 minutes for big PDFs).
3. **Review & correct** → check the green outline, blue lugs and side profile on the drawing. If a red banner lists missing values, press **Estimate missing dimensions** or type values into the table.
4. **Build 3D + exports** → **3D preview** (rotate; the section plane cuts through the sole).
5. **Export** → **Download zip**. On Windows with Rhino installed, **Open in Rhino** opens everything directly.

**Nothing is saved:** stopping the server deletes that session's uploads and results. Remind the user to download the zip.

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `uv` / `npm` "not recognized" right after installing | PATH not refreshed: new terminal, or the PATH line above |
| "running scripts is disabled on this system" | Use `powershell -ExecutionPolicy Bypass -File .\start.ps1` (no system change needed) |
| `uv sync` fails downloading | Network/proxy. Retry; behind a proxy set `HTTPS_PROXY`. Needs Python 3.12 wheels for CadQuery (uv picks them) |
| Port 8765 in use | sole2cad is probably already running: open the URL, or use another port |
| Callout text is never read | Tesseract missing (optional). Install it, or use Estimate / type values |
| "Open in Rhino" greyed out | Rhino 8/9 not found (Windows only). Set `SOLE2CAD_RHINO` to the full path of `Rhino.exe` if it's installed somewhere unusual |
| Build says values are missing | Press **Estimate missing dimensions** on the Review page |
| Browser shows an old page after an update | Hard refresh (Ctrl+F5) |

## Useful commands (from the project folder)

* Run the tests (should all pass; the ones that need private samples skip themselves):

```bash
uv run pytest -m "not slow"
```

* Command-line version of the same engine:

```bash
uv run sole2cad extract <drawing> --size "US M 9" -o outputs/<name>
```

```bash
uv run sole2cad build outputs/<name>/spec.json
```

* Rebuild the web app after frontend changes (needs Node):

```bash
cd web && npm ci && npm run build
```

## Project map

* `src/sole2cad/`: Python engine.
  * `ingest/`: file loading.
  * `extract/`: outline, lugs, sections, OCR.
  * `spec/`: data model and edits, including `estimate.py`.
  * `geometry/`: 3D solid.
  * `export/`: CAD files.
  * `api/`: FastAPI web server.
  * `cli.py`: the `sole2cad` command.
* `web/`: React + Vite frontend. `web/dist` is the built site the server serves.
* `docs/`: `EXTRACTION.md`, `GEOMETRY.md`, `RHINO.md`, `ACCURACY.md`, `DEPLOY.md` (optional online hosting).
* `tests/`: pytest suite, including a browser end-to-end test that uses Edge or Chrome.
* `start.ps1` / `start.sh` (run the app) and `doctor.ps1` / `doctor.sh` (check setup).
