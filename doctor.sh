#!/usr/bin/env bash
# sole2cad setup check (macOS / Linux). Changes nothing; prints what is missing and the fix.
# Exit code 0 = ready to run ./start.sh. (AI assistants: see AGENTS.md.)
cd "$(dirname "$0")"
ready=1
show() { printf "[%-8s] %s\n" "$1" "$2"; [ -n "${3:-}" ] && printf "           fix: %s\n" "$3"; }

echo "sole2cad doctor - $(date '+%Y-%m-%d %H:%M')"
echo "folder: $(pwd)"; echo
show INFO "$(uname -sm)"

for p in "$HOME/.local/bin" "$HOME/.cargo/bin" /opt/homebrew/bin /usr/local/bin; do PATH="$PATH:$p"; done
if command -v uv >/dev/null 2>&1; then show OK "uv: $(uv --version)"
else ready=0; show MISSING "uv (installs Python 3.12 for you)" "curl -LsSf https://astral.sh/uv/install.sh | sh   (or: brew install uv), then open a new terminal"; fi

if [ -x .venv/bin/python ]; then
  if .venv/bin/python -c "import sole2cad, cadquery, cv2, fitz, fastapi" 2>/dev/null; then show OK "Python environment (.venv) with sole2cad, CadQuery, OpenCV, PyMuPDF, FastAPI"
  else ready=0; show MISSING "Python environment incomplete" "uv sync"; fi
else ready=0; show MISSING "Python environment (.venv) not created yet" "uv sync   (or just run ./start.sh)"; fi

if [ -f web/dist/index.html ]; then show OK "web app built (web/dist)"
elif command -v npm >/dev/null 2>&1; then show OPTIONAL "web app not built yet; start.sh will build it with Node"
else ready=0; show MISSING "web app not built and Node.js not found" "brew install node   (or use the shared zip, which includes web/dist)"; fi

if command -v tesseract >/dev/null 2>&1; then show OK "Tesseract OCR: $(tesseract --version 2>&1 | head -n1)"
else show OPTIONAL "Tesseract OCR not found: callout text won't be read" "brew install tesseract   (Linux: sudo apt install tesseract-ocr)"; fi

show OPTIONAL "Open in Rhino / Verify in Rhino are Windows-only; download the zip and open sole2cad.3dm in Rhino for Mac"
echo
if [ "$ready" = 1 ]; then echo "READY. Start it with:  ./start.sh"; exit 0
else echo "NOT READY YET. Run the 'fix' commands above, then run this check again."; exit 1; fi
