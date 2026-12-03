# sole2cad backend (+ the web app) for a public deployment: Render, Railway, Fly.io, ...
# See docs/DEPLOY.md. Runs `sole2cad serve --hosted`: per-visitor sessions, nothing kept.

# ---- 1. build the web app (also served by the backend, so the backend URL works alone)
FROM node:22-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/ ./
RUN npm run build

# ---- 2. Python runtime
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH=/opt/venv/bin:$PATH \
    SOLE2CAD_HOSTED=1

# Tesseract for OCR; GL/X libs that OpenCascade (CadQuery) and OpenCV load at import time
RUN apt-get update && apt-get install -y --no-install-recommends \
        tesseract-ocr libgl1 libglib2.0-0 libxrender1 libxext6 libsm6 libfontconfig1 libgomp1 \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.13 /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src/ ./src/
RUN uv sync --frozen --no-dev
COPY --from=web /web/dist ./web/dist

# unprivileged user; sessions live in /tmp and are deleted on expiry / restart
RUN useradd --create-home app
USER app
EXPOSE 8000
ENV PORT=8000
CMD ["sole2cad", "serve", "--hosted"]
