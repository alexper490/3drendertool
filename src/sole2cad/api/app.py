"""sole2cad local web API (FastAPI). Serve with `sole2cad serve` (binds 127.0.0.1 only).

All routes live under /api; the built web app (web/dist) is served at /.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import re
import shutil
import threading
import time
import zipfile
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ValidationError

from ..config import Config, load_config
from ..extract.scale import outsole_length_for_size, parse_size
from ..spec import Spec, json_schema
from ..spec.ops import (
    apply_manual_scale,
    apply_target_length,
    recompute_measures,
    required_missing,
    set_value,
)
from ..spec.schema import ScaleMethod
from . import ai
from .jobs import JobManager
from .store import Conflict, NotFound, ProjectStore

EXPORT_GROUPS = {
    "3dm": ["sole2cad.3dm", "source_page.png"],
    "step": ["outsole.step", "material_zones.step"],
    "dxf": ["sole2cad.dxf"],
    "svg": ["sole2cad.svg"],
    "stl": ["outsole.stl"],
    "glb": ["outsole.glb"],
    "script": ["build_in_rhino.py", "build_params.json", "spec.json", "source_page.png"],
    "report": [
        "export_report.html",
        "thumb_bottom.png",
        "thumb_side.png",
        "thumb_iso.png",
        "build_log.json",
        "rhino_check.json",
    ],
}
LOCAL_HOSTS = {"127.0.0.1", "::1", "localhost", "testclient"}
SID_RE = re.compile(r"^[A-Za-z0-9-]{16,64}$")


class ExtractReq(BaseModel):
    file_id: str
    size: str | None = None
    view_overrides: dict[str, str] | None = None


class ValueReq(BaseModel):
    path: str
    value: float | None
    unit: str | None = None


class ScaleReq(BaseModel):
    mode: str  # points | size | length
    p1: list[float] | None = None
    p2: list[float] | None = None
    distance_mm: float | None = None
    size: str | None = None
    length_mm: float | None = None


class BuildReq(BaseModel):
    overrides: dict | None = None


class ConfReq(BaseModel):
    confidential: bool


class SettingsReq(BaseModel):
    ai_enabled: bool


class AIReq(BaseModel):
    file_id: str


def create_app(
    root: Path | None = None,
    cfg: Config | None = None,
    web_dist: Path | None = None,
    ephemeral: bool = False,
    hosted: bool = False,
    access_code: str | None = None,
    allowed_origins: list[str] | None = None,
    session_ttl_s: float = 2 * 3600,
    max_upload_mb: float = 80,
) -> FastAPI:
    """`ephemeral=True`: the projects folder is a throw-away session folder (the UI says so).

    `hosted=True` (public web deployment): requests may come from anywhere; each browser tab
    has its own session id and only ever sees its own projects; an optional access code gates
    the API; projects are deleted after `session_ttl_s` of inactivity; Rhino features are off.
    """
    cfg = cfg or load_config()
    root = Path(root) if root else Path("outputs") / "projects"
    store = ProjectStore(root, cfg)
    jobs = JobManager()
    app = FastAPI(title="sole2cad", version="0.2.0")
    app.state.store, app.state.jobs = store, jobs

    open_paths = {"/api/health", "/api/config"}

    def owner_ok(pid: str, sid: str) -> bool:
        try:
            pj = store.path(pid) / "project.json"
        except NotFound:
            return True  # let the route answer 404
        try:
            ok = json.loads(pj.read_text(encoding="utf-8")).get("owner") == sid
        except (OSError, json.JSONDecodeError):
            return False
        if ok:
            os.utime(pj)  # activity keeps the project alive
        return ok

    @app.middleware("http")
    async def guard(request: Request, call_next):
        path = request.url.path
        if not hosted:
            host = request.client.host if request.client else ""
            if host not in LOCAL_HOSTS:
                return JSONResponse(
                    {"detail": "sole2cad only serves this computer (localhost)"}, status_code=403
                )
            return await call_next(request)
        if request.method == "OPTIONS" or not path.startswith("/api") or path in open_paths:
            return await call_next(request)
        q = request.query_params
        if access_code and (request.headers.get("x-access-code") or q.get("code")) != access_code:
            return JSONResponse({"detail": "access code required", "code": "access"}, 401)
        sid = request.headers.get("x-session") or q.get("sid") or ""
        if not SID_RE.match(sid):
            return JSONResponse({"detail": "missing session id", "code": "session"}, 401)
        request.state.sid = sid
        clen = request.headers.get("content-length")
        if clen and clen.isdigit() and int(clen) > max_upload_mb * 1e6:
            return JSONResponse({"detail": f"upload larger than {max_upload_mb:g} MB"}, 413)
        m = re.match(r"^/api/projects/([0-9a-f]{12})(/|$)", path)
        if m and not owner_ok(m.group(1), sid):
            return JSONResponse({"detail": "not found"}, 404)
        m = re.match(r"^/api/jobs/([0-9a-f]+)", path)
        if m:
            j = jobs.get(m.group(1))
            if j is not None and not owner_ok(j.project, sid):
                return JSONResponse({"detail": "no such job"}, 404)
        return await call_next(request)

    # added after guard so CORS is the outermost layer: refusals (401/404) carry CORS headers
    if hosted:
        from fastapi.middleware.cors import CORSMiddleware

        app.add_middleware(
            CORSMiddleware,
            allow_origins=allowed_origins or ["*"],
            allow_methods=["*"],
            allow_headers=["*"],
            expose_headers=["ETag", "X-Scale-Factor", "Content-Disposition"],
        )

    if hosted:

        def sweep():
            while True:
                time.sleep(300)
                cutoff = time.time() - session_ttl_s
                for d in list(store.root.iterdir()):
                    pj = d / "project.json"
                    try:
                        if pj.is_file() and pj.stat().st_mtime < cutoff and not jobs.active(d.name):
                            shutil.rmtree(d, ignore_errors=True)
                    except OSError:
                        continue

        threading.Thread(target=sweep, daemon=True, name="sole2cad-sweep").start()

    def no_rhino_online():
        if hosted:
            raise HTTPException(
                403, "Rhino features are only available when sole2cad runs on your own computer"
            )

    def nf(fn):
        try:
            return fn()
        except NotFound as e:
            raise HTTPException(404, f"not found: {e}") from e
        except Conflict as e:
            raise HTTPException(409, str(e)) from e

    def spec_payload(pid: str):
        spec, version = store.load_spec(pid)
        body = {
            "spec": json.loads(spec.model_dump_json()),
            "version": version,
            "required_missing": required_missing(spec),
        }
        return JSONResponse(body, headers={"ETag": f'"{version}"'})

    # ------------------------------------------------------------------ general
    @app.get("/api/health")
    def health():
        return {"ok": True}

    @app.get("/api/config")
    def config():
        from ..rhino import find_rhino

        return {
            "confidential_patterns": cfg.confidential_patterns,
            "ai_model": ai.MODEL,
            "ai_api_key_present": bool(os.environ.get("ANTHROPIC_API_KEY")),
            "rhino": "" if hosted else str(find_rhino() or ""),
            "export_groups": list(EXPORT_GROUPS),
            "ephemeral": ephemeral or hosted,
            "hosted": hosted,
            "access_code_required": bool(hosted and access_code),
            "session_ttl_min": round(session_ttl_s / 60) if hosted else None,
        }

    @app.get("/api/schema")
    def schema():
        return json_schema()

    # ------------------------------------------------------------------ projects
    @app.get("/api/projects")
    def list_projects(request: Request):
        if hosted:
            return [p for p in store.list() if p.get("owner") == request.state.sid]
        return store.list()

    @app.post("/api/projects")
    def create_project(request: Request, name: str = Form("untitled")):
        if not hosted:
            return store.create(name)
        proj = store.create(name)
        proj["owner"] = request.state.sid
        store.write(proj["id"], proj)
        return proj

    @app.get("/api/projects/{pid}")
    def get_project(pid: str):
        proj = nf(lambda: store.read(pid))
        p = store.path(pid)
        proj["has_spec"] = (p / "spec.json").is_file()
        proj["has_export"] = (p / "export" / "build_log.json").is_file()
        proj["spec_version"] = store.spec_version(pid)
        proj["jobs"] = [j.view() for j in jobs.active(pid)]
        return proj

    @app.delete("/api/projects/{pid}")
    def delete_project(pid: str):
        if jobs.active(pid):
            raise HTTPException(409, "a job is still running for this project")
        nf(lambda: store.delete(pid))
        return {"deleted": pid}

    @app.put("/api/projects/{pid}/settings")
    def settings(pid: str, req: SettingsReq):
        proj = nf(lambda: store.read(pid))
        proj.setdefault("settings", {})["ai_enabled"] = req.ai_enabled
        store.write(pid, proj)
        return proj["settings"]

    # ------------------------------------------------------------------ files
    @app.post("/api/projects/{pid}/files")
    async def upload(
        pid: str, files: Annotated[list[UploadFile], File()], confidential: str = Form("")
    ):
        nf(lambda: store.path(pid))
        marked = {s.strip() for s in confidential.split(",") if s.strip()}
        out = []
        for f in files:
            data = await f.read()
            try:
                out.append(
                    await asyncio.to_thread(
                        store.add_file, pid, f.filename or "upload", data, f.filename in marked
                    )
                )
            except ValueError as e:
                raise HTTPException(415, str(e)) from e
        return out

    @app.patch("/api/projects/{pid}/files/{fid}")
    def patch_file(pid: str, fid: str, req: ConfReq):
        return nf(lambda: store.set_confidential(pid, fid, req.confidential))

    @app.get("/api/projects/{pid}/files/{fid}/pages/{n}")
    def page_preview(pid: str, fid: str, n: int):
        p = nf(lambda: store.path(pid)) / "ingest" / fid / "pages" / f"page_{n:03d}.png"
        if not p.is_file():
            raise HTTPException(404, "no such page")
        return FileResponse(p, media_type="image/png")

    @app.get("/api/projects/{pid}/source/{fid}")
    def source_image(pid: str, fid: str, page: int = 0):
        """The normalised page the spec's pixel coordinates refer to."""
        p = nf(lambda: store.path(pid)) / "extract" / fid / "pages" / f"page_{page:03d}.png"
        if not p.is_file():
            raise HTTPException(404, "run extraction first")
        return FileResponse(p, media_type="image/png")

    @app.get("/api/projects/{pid}/overlay/{fid}")
    def overlay(pid: str, fid: str):
        p = nf(lambda: store.path(pid)) / "extract" / fid / "overlay.png"
        if not p.is_file():
            raise HTTPException(404, "run extraction first")
        return FileResponse(p, media_type="image/png")

    # ------------------------------------------------------------------ jobs
    @app.get("/api/jobs/{jid}")
    def job(jid: str):
        j = jobs.get(jid)
        if j is None:
            raise HTTPException(404, "no such job")
        v = j.view()
        if hosted:
            v["detail"] = None  # tracebacks show server paths
        return v

    @app.get("/api/jobs/{jid}/events")
    async def job_events(jid: str):
        j = jobs.get(jid)
        if j is None:
            raise HTTPException(404, "no such job")

        async def gen():
            last = None
            while True:
                v = j.view()
                snap = (v["status"], v["progress"], v["message"])
                if snap != last:
                    yield f"data: {json.dumps(v)}\n\n"
                    last = snap
                if v["status"] in ("done", "error"):
                    break
                await asyncio.sleep(0.5)

        return StreamingResponse(gen(), media_type="text/event-stream")

    # ------------------------------------------------------------------ extract
    @app.post("/api/projects/{pid}/extract")
    def extract(pid: str, req: ExtractReq):
        entry, path = nf(lambda: store.file(pid, req.file_id))
        size = parse_size(req.size) if req.size else None

        def run(job):
            from ..pipeline import ExtractOptions, run_extract

            job.message, job.progress = f"reading {entry['name']}", 0.1
            out = store.path(pid) / "extract" / entry["id"]
            opts = ExtractOptions(
                size=size, project_name=store.read(pid)["name"], view_overrides=req.view_overrides
            )
            if hosted:  # separate low-priority process keeps the web server responsive
                from . import isolate

                spec = Spec.model_validate_json(
                    isolate.run(isolate.extract_job, str(path), str(out), cfg, opts)
                )
            else:
                spec, files, _ = run_extract(path, out, cfg, opts)
            job.message, job.progress = "saving spec", 0.9
            with store.lock(pid):
                version = store.save_spec(pid, spec)
                proj = store.read(pid)
                proj["active_file"] = entry["id"]
                store.write(pid, proj)
            return {
                "version": version,
                "warnings": spec.warnings,
                "required_missing": required_missing(spec),
            }

        return jobs.submit("extract", pid, run).view()

    # ------------------------------------------------------------------ spec
    @app.get("/api/projects/{pid}/spec")
    def get_spec(pid: str):
        return nf(lambda: spec_payload(pid))

    @app.put("/api/projects/{pid}/spec")
    async def put_spec(pid: str, request: Request, if_match: str | None = Header(None)):
        body = await request.json()
        raw = body.get("spec", body)
        try:
            spec = Spec.model_validate(raw)  # same model the JSON Schema is generated from
        except ValidationError as e:
            raise HTTPException(422, json.loads(e.json())) from e
        expected = int(if_match.strip('"')) if if_match else body.get("version")
        with store.lock(pid):
            old, _ = nf(lambda: store.load_spec(pid))
            if spec.outline and (old.outline is None or spec.outline.points != old.outline.points):
                recompute_measures(spec)
            nf(lambda: store.save_spec(pid, spec, expected))
        return nf(lambda: spec_payload(pid))

    @app.post("/api/projects/{pid}/spec/value")
    def put_value(pid: str, req: ValueReq, if_match: str | None = Header(None)):
        with store.lock(pid):
            spec, version = nf(lambda: store.load_spec(pid))
            if if_match and int(if_match.strip('"')) != version:
                raise HTTPException(409, "spec changed on the server; reload")
            try:
                set_value(spec, req.path, req.value, req.unit)
            except (KeyError, AttributeError, IndexError) as e:
                raise HTTPException(422, f"{req.path}: {e}") from e
            store.save_spec(pid, spec)
        return nf(lambda: spec_payload(pid))

    @app.post("/api/projects/{pid}/scale")
    def scale(pid: str, req: ScaleReq):
        with store.lock(pid):
            spec, _ = nf(lambda: store.load_spec(pid))
            try:
                if req.mode == "points":
                    factor = apply_manual_scale(spec, req.p1, req.p2, req.distance_mm)
                elif req.mode == "size":
                    size = parse_size(req.size or "")
                    length, note = outsole_length_for_size(size, cfg)
                    spec.meta.size = size
                    factor = apply_target_length(spec, length, note, ScaleMethod.size_table)
                elif req.mode == "length":
                    factor = apply_target_length(
                        spec,
                        float(req.length_mm),
                        f"overall length {req.length_mm} mm (review UI)",
                        ScaleMethod.manual,
                    )
                else:
                    raise ValueError("mode must be points, size or length")
            except (ValueError, TypeError) as e:
                raise HTTPException(422, str(e)) from e
            store.save_spec(pid, spec)
        r = nf(lambda: spec_payload(pid))
        r.headers["X-Scale-Factor"] = f"{factor:.6f}"
        return r

    @app.post("/api/projects/{pid}/estimate")
    def estimate(pid: str, if_match: str | None = Header(None)):
        """Fill every missing dimension with a reasoned estimate (status estimated)."""
        from ..spec.estimate import estimate_missing

        with store.lock(pid):
            spec, version = nf(lambda: store.load_spec(pid))
            if if_match and int(if_match.strip('"')) != version:
                raise HTTPException(409, "spec changed on the server; reload")
            filled = estimate_missing(spec, cfg)
            store.save_spec(pid, spec)
        r = nf(lambda: spec_payload(pid))
        body = json.loads(r.body)
        body["filled"] = [f.as_dict() for f in filled]
        return JSONResponse(body, headers={"ETag": r.headers["etag"]})

    # ------------------------------------------------------------------ build / exports
    @app.post("/api/projects/{pid}/build")
    def build(pid: str, req: BuildReq):
        spec, _ = nf(lambda: store.load_spec(pid))
        missing = required_missing(spec)
        if missing:
            raise HTTPException(
                422, {"message": "required values missing", "required_missing": missing}
            )

        def run(job):

            job.message, job.progress = "building solid and exports", 0.1
            src_page = None
            proj = store.read(pid)
            if proj.get("active_file"):
                pages = store.path(pid) / "extract" / proj["active_file"] / "pages"
                src_page = pages if pages.is_dir() else None
            p = store.path(pid)
            # the build reads page images from <spec dir>/pages
            if src_page is not None:
                import shutil

                dst = p / "pages"
                if dst.exists():
                    shutil.rmtree(dst)
                shutil.copytree(src_page, dst)
            from . import isolate

            args = (str(store.spec_path(pid)), str(p / "export"), req.overrides)
            summary = isolate.run(isolate.build_job, *args) if hosted else isolate.build_job(*args)
            return {
                **summary,
                "estimated_warning": "spec not confirmed: exports are built from estimated values"
                if not spec.confirmed
                else None,
            }

        return jobs.submit("build", pid, run).view()

    def export_dir(pid: str) -> Path:
        d = nf(lambda: store.path(pid)) / "export"
        if not (d / "build_log.json").is_file():
            raise HTTPException(404, "no exports yet: build first")
        return d

    @app.get("/api/projects/{pid}/exports")
    def exports(pid: str):
        d = export_dir(pid)
        log = json.loads((d / "build_log.json").read_text(encoding="utf-8"))
        rc = d / "rhino_check.json"
        return {
            "files": sorted(f.name for f in d.iterdir() if f.is_file()),
            "groups": {k: [n for n in v if (d / n).is_file()] for k, v in EXPORT_GROUPS.items()},
            "validation": log.get("validation"),
            "lugs": log.get("lugs"),
            "method": log.get("method"),
            "params": log.get("params"),
            "rhino_check": json.loads(rc.read_text(encoding="utf-8")).get("summary")
            if rc.is_file()
            else None,
        }

    @app.get("/api/projects/{pid}/exports/file/{name}")
    def export_file(pid: str, name: str):
        d = export_dir(pid)
        p = (d / name).resolve()
        if p.parent != d.resolve() or not p.is_file():
            raise HTTPException(404, "no such export file")
        return FileResponse(p, filename=name)

    @app.get("/api/projects/{pid}/exports/zip")
    def export_zip(pid: str, types: str = ",".join(EXPORT_GROUPS)):
        d = export_dir(pid)
        names: list[str] = []
        for t in [t.strip() for t in types.split(",") if t.strip()]:
            if t not in EXPORT_GROUPS:
                raise HTTPException(422, f"unknown export type {t!r}; one of {list(EXPORT_GROUPS)}")
            names += [n for n in EXPORT_GROUPS[t] if (d / n).is_file() and n not in names]
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for n in names:
                z.write(d / n, n)
        proj = store.read(pid)
        fname = f"sole2cad_{proj['name']}.zip".replace(" ", "_")
        return Response(
            buf.getvalue(),
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{fname}"'},
        )

    @app.post("/api/projects/{pid}/verify-rhino")
    def verify_rhino(pid: str):
        no_rhino_online()
        d = export_dir(pid)

        def run(job):
            from ..rhino import run_rhino_verify

            job.message, job.progress = "Rhino is checking the exports", 0.2
            return run_rhino_verify(d).get("summary", {})

        return jobs.submit("verify-rhino", pid, run).view()

    @app.post("/api/projects/{pid}/open-rhino")
    def open_rhino(pid: str):
        """Open the built project in the installed Rhino (copies the files to Documents)."""
        from ..rhino import open_in_rhino, rhino_folder_for

        no_rhino_online()
        proj = nf(lambda: store.read(pid))
        try:
            return open_in_rhino(export_dir(pid), rhino_folder_for(proj["name"]))
        except FileNotFoundError as e:
            raise HTTPException(409, str(e)) from e
        except RuntimeError as e:
            raise HTTPException(503, str(e)) from e

    # ------------------------------------------------------------------ AI (optional)
    def ai_errors(fn):
        try:
            return fn()
        except ai.ConfidentialRefused as e:
            raise HTTPException(403, {"code": "confidential", "message": str(e)}) from e
        except ai.AIDisabled as e:
            raise HTTPException(403, {"code": "disabled", "message": str(e)}) from e
        except ai.ConsentRequired as e:
            raise HTTPException(409, {"code": "consent_required", "plan": e.plan}) from e
        except (NotFound, FileNotFoundError) as e:
            raise HTTPException(404, str(e)) from e

    @app.get("/api/projects/{pid}/ai")
    def ai_get(pid: str):
        return nf(lambda: ai.ai_status(store, pid))

    @app.post("/api/projects/{pid}/ai/plan")
    def ai_plan(pid: str, req: AIReq):
        def go():
            ai.assert_sendable(store, pid, req.file_id)
            return ai.describe_send(store, pid, req.file_id)

        return ai_errors(go)

    @app.post("/api/projects/{pid}/ai/consent")
    def ai_consent(pid: str, req: AIReq):
        return ai_errors(lambda: ai.record_consent(store, pid, req.file_id))

    @app.post("/api/projects/{pid}/ai/read")
    def ai_read(pid: str, req: AIReq):
        # synchronous pre-checks so refusals come back as errors immediately
        def pre():
            ai.assert_sendable(store, pid, req.file_id)
            st = ai.ai_status(store, pid)
            if not st["enabled"]:
                raise ai.AIDisabled("AI callout reading is off for this project")
            if not st["api_key_present"]:
                raise ai.AIDisabled("ANTHROPIC_API_KEY is not set in the server environment")
            if req.file_id not in store.read(pid).get("ai_consent", {}):
                raise ai.ConsentRequired(ai.describe_send(store, pid, req.file_id))

        ai_errors(pre)
        return jobs.submit(
            "ai-read", pid, lambda job: ai.read_callouts(store, pid, req.file_id)
        ).view()

    # ------------------------------------------------------------------ web app
    dist = web_dist or (Path(__file__).resolve().parents[3] / "web" / "dist")
    if dist.is_dir():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

        @app.get("/{path:path}")
        def spa(path: str):
            f = (dist / path).resolve()
            if path and f.is_file() and dist.resolve() in f.parents:
                return FileResponse(f)
            return FileResponse(dist / "index.html")

    return app
