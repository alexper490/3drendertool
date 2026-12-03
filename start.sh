#!/usr/bin/env bash
# sole2cad: one-command start for macOS / Linux.
#   ./start.sh            set up if needed, build the web app if needed, serve, open browser
#   ./start.sh 8766       use another port
# Nothing is saved: uploads and results live in a temporary folder deleted when you stop it.
# "Open in Rhino" / "Verify in Rhino" are Windows-only; download the zip and open it in Rhino.
set -euo pipefail
cd "$(dirname "$0")"
PORT="${1:-8765}"

if ! command -v uv >/dev/null 2>&1; then
  for p in "$HOME/.local/bin/uv" "$HOME/.cargo/bin/uv" /opt/homebrew/bin/uv /usr/local/bin/uv; do
    [ -x "$p" ] && export PATH="$(dirname "$p"):$PATH" && break
  done
fi
if ! command -v uv >/dev/null 2>&1; then
  echo "uv not found. Install it:  curl -LsSf https://astral.sh/uv/install.sh | sh   (or: brew install uv)"
  echo "then open a new terminal and run ./start.sh again (./doctor.sh checks everything)."
  exit 1
fi

if [ ! -x .venv/bin/sole2cad ]; then
  echo "Setting up the Python environment (first run, a few minutes)..."
  uv sync
fi
command -v tesseract >/dev/null 2>&1 || echo "note: Tesseract OCR not found (callout text won't be read). macOS: brew install tesseract"

if [ ! -f web/dist/index.html ]; then
  command -v npm >/dev/null 2>&1 || { echo "web/dist is missing and Node.js was not found (brew install node)"; exit 1; }
  (cd web && { [ -d node_modules ] || npm ci; } && npm run build)
fi

URL="http://127.0.0.1:$PORT/"
echo "sole2cad is starting at $URL  (Ctrl+C to stop)"
( for _ in $(seq 1 60); do
    if curl -fs "${URL}api/health" >/dev/null 2>&1; then
      (command -v open >/dev/null && open "$URL") || (command -v xdg-open >/dev/null && xdg-open "$URL") || true
      break
    fi
    sleep 0.5
  done ) &
exec .venv/bin/sole2cad serve --port "$PORT"
