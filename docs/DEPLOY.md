# Putting sole2cad online (Vercel link + backend)

The website runs on **Vercel**. The engine (Python, CadQuery, Tesseract) runs on a **container host** — this guide uses **Render**, and the same `Dockerfile` works on Railway or Fly.io. Vercel can't run the engine itself: it's too large for Vercel functions, builds take 10–60 s, and it needs the Tesseract program installed.

```
visitor ──> https://<app>.vercel.app  (React site)
                │  every /api call goes straight to the backend
                ▼
            https://<backend>.onrender.com  (Docker: sole2cad serve --hosted)
```

## What "hosted mode" does

* **Private per tab:** each browser tab gets its own session id and only ever sees its own projects. Other visitors' files are never listed or reachable.
* **Nothing is kept:**
  * Uploads and results live in a temporary folder inside the container.
  * They are deleted after **120 minutes without activity** (`SOLE2CAD_SESSION_TTL_MIN`), and whenever the service restarts or redeploys.
  * Files are never sent to Vercel; Vercel only serves the website.
* **Optional access code** (`SOLE2CAD_ACCESS_CODE`): visitors type it once per tab. Without it, anyone with the link can use your server (and your compute).
* **No Rhino features online:** the server can't open Rhino on a visitor's computer, so the Export page tells people to download the zip and open it in Rhino.
* **Uploads capped** at 80 MB (`SOLE2CAD_MAX_UPLOAD_MB`).

## Step 1: backend on Render

1. Sign in at render.com with GitHub. Click **New → Web Service** and pick the repo **alexper490/3drendertool**.
2. Render detects the `Dockerfile`; keep **Language: Docker**. Leave the root directory empty.
3. **Instance type:** choose one with **at least 2 GB RAM**. CAD builds need it; the free 512 MB instance will run out of memory on builds and also sleeps when idle.
4. Under **Environment variables**, add:
   * `SOLE2CAD_ACCESS_CODE` = a code you choose (recommended).
   * `SOLE2CAD_ALLOWED_ORIGINS` = leave empty for now. You'll set it in step 3.
5. Set **Health check path** to `/api/health`.
6. Click **Create Web Service**. The first build takes about 5–10 minutes.
7. When it's live, note the URL, e.g. `https://sole2cad-xxxx.onrender.com`. Open `https://sole2cad-xxxx.onrender.com/api/health`; it should show `{"ok":true}`. The backend URL by itself also serves the full app, which is handy for a quick check.

## Step 2: website on Vercel

1. At vercel.com, click **Add New → Project** and import **alexper490/3drendertool**.
2. **Root Directory:** `web`. Vercel then reads `web/vercel.json` (Vite, `npm run build`, output `dist`).
3. Under **Environment Variables**, add `VITE_API_BASE` = your Render URL from step 1 (no trailing slash).
4. Click **Deploy**. You get the link, e.g. `https://3drendertool.vercel.app`.

## Step 3: lock the backend to your Vercel site

On Render → your service → **Environment**, set `SOLE2CAD_ALLOWED_ORIGINS` = your Vercel URL, e.g. `https://3drendertool.vercel.app`. Use a comma between several URLs. Save; Render redeploys.

Done. Share the Vercel link (and the access code).

## Good to know

* **One build at a time:** builds run one after another, so if several people press Build together, they queue.
* **Updating:** pushing to GitHub redeploys both automatically. A backend redeploy wipes active sessions, by design.
* **Cost:** Vercel's hobby tier is enough for the website. The backend needs a paid instance with about 2 GB RAM; check Render's current pricing.
* **AI callout reader:** stays off unless you add `ANTHROPIC_API_KEY` on Render. It uses Claude's API; an OpenAI key won't work with it. It isn't needed: the "Estimate missing dimensions" button covers missing values.
* **Local test of the container** (needs Docker Desktop):

```powershell
docker build -t sole2cad .
```

```powershell
docker run --rm -p 8000:8000 -e SOLE2CAD_ACCESS_CODE=test sole2cad
```

Then open http://localhost:8000.
