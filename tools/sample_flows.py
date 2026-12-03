"""Run the web-app flow on every drawing in samples/, then Rhino-verify.

    .venv\\Scripts\\python.exe tools\\sample_flows.py [--no-rhino] [--size "US M 9"] [--only X]

samples/ is git-ignored: put your own drawings there. Each one goes through the same HTTP API
the UI calls: create project -> upload -> extract -> apply only the fixes the gate demands -> build -> verify in Rhino -> score callouts
against samples/golden.json when that file has an entry for it.

CONFIDENTIAL files (flagged by the app's confidential_patterns) run locally with AI off and print
FLAGS ONLY: no names of features, no dimensions, no text. Projects land in outputs/projects/
(git-ignored). Nothing is sent anywhere.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from sole2cad.api import create_app  # noqa: E402
from sole2cad.eval import load_golden, markdown_table, score_callouts, summarize  # noqa: E402
from sole2cad.spec import Spec  # noqa: E402

SAMPLES_DIR = ROOT / "samples"
DRAWING_TYPES = {".pdf", ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".heic"}
# value typed by the "user" when the gate asks for it (sketch has no callouts)
MANUAL_DEFAULTS = {"thicknesses.base_thickness": 3.0}


def wait(c, job, timeout=900):
    t0 = time.time()
    while time.time() - t0 < timeout:
        j = c.get(f"/api/jobs/{job['id']}").json()
        if j["status"] in ("done", "error"):
            return j
        time.sleep(0.5)
    raise TimeoutError(job["kind"])


def run_one(c, name: str, size: str, rhino: bool) -> dict:
    t0 = time.time()
    actions = []
    pid = c.post("/api/projects", data={"name": f"flow {Path(name).stem}"}).json()["id"]
    with open(SAMPLES_DIR / name, "rb") as fh:
        f = c.post(f"/api/projects/{pid}/files", files={"files": (name, fh)}).json()[0]
    conf = bool(f["confidential"])
    actions.append("upload")
    out: dict = {"name": "CONFIDENTIAL" if conf else name, "confidential": conf}
    out["ai_enabled"] = c.get(f"/api/projects/{pid}/ai").json()["enabled"]
    if conf:
        # prove the backend refuses even with the project toggle switched on (no network: the
        # refusal happens before any client is created)
        c.put(f"/api/projects/{pid}/settings", json={"ai_enabled": True})
        r = c.post(f"/api/projects/{pid}/ai/read", json={"file_id": f["id"]})
        out["ai_send_refused"] = r.status_code == 403 and "confidential" in r.text
        c.put(f"/api/projects/{pid}/settings", json={"ai_enabled": False})
        out["ai_log_written"] = (ROOT / "outputs" / "projects" / pid / "ai_log.jsonl").exists()

    j = wait(
        c, c.post(f"/api/projects/{pid}/extract", json={"file_id": f["id"], "size": size}).json()
    )
    out["extract_ok"] = j["status"] == "done"
    actions.append(f"extract (size {size})")
    if not out["extract_ok"]:
        return out
    body = c.get(f"/api/projects/{pid}/spec").json()
    missing = body["required_missing"]
    out["gate_missing_after_extract"] = list(missing)
    for path in missing:
        if path in MANUAL_DEFAULTS:
            etag = c.get(f"/api/projects/{pid}/spec").headers["etag"]
            r = c.post(
                f"/api/projects/{pid}/spec/value",
                json={"path": path, "value": MANUAL_DEFAULTS[path]},
                headers={"If-Match": etag},
            )
            assert r.status_code == 200, r.text
            actions.append(f"type {path}")
        elif path == "scale":
            c.post(f"/api/projects/{pid}/scale", json={"mode": "size", "size": size})
            actions.append("set scale")
    body = c.get(f"/api/projects/{pid}/spec").json()
    out["gate_missing_before_build"] = body["required_missing"]

    jb = wait(c, c.post(f"/api/projects/{pid}/build", json={}).json())
    actions.append("build")
    out["build_ok"] = jb["status"] == "done"
    if out["build_ok"]:
        ex = c.get(f"/api/projects/{pid}/exports").json()
        v = ex.get("validation", {})
        out["solid_valid"] = bool(v.get("ok"))
        lugs = ex.get("lugs", [])
        out["lugs_all_ok"] = bool(lugs) and all(lg["status"] == "ok" for lg in lugs)
        z = c.get(f"/api/projects/{pid}/exports/zip")
        out["zip_ok"] = z.status_code == 200 and len(z.content) > 1000
        actions.append("download zip")
        if rhino:
            jr = wait(c, c.post(f"/api/projects/{pid}/verify-rhino").json())
            s = jr.get("result") or {}
            out["rhino"] = {
                k: s.get(k) for k in ("3dm_ok", "step_ok", "dxf_ok", "build_ok", "all_ok")
            }
        if not conf:
            spec = Spec.model_validate(c.get(f"/api/projects/{pid}/spec").json()["spec"])
            m = spec.outline.measures
            out["outline_mm"] = {
                k: getattr(m, k).value
                for k in ("overall_length", "ball_width", "waist_width", "heel_width")
            }
            out["lugs_found"] = len(spec.tread.lugs)
            out["lugs_built"] = sum(lg["status"] == "ok" for lg in lugs)
            out["sections"] = sorted(s.label for s in spec.sections)
            out["callouts_read"] = len(spec.callouts)
            out["params"] = {
                k: ex["params"].get(k)
                for k in ("base_thickness", "lug_depth", "wall_height", "toe_spring", "heel_lift")
                if k in ex["params"]
            }
            golden_file = SAMPLES_DIR / "golden.json"
            gold = load_golden(golden_file).get(name) if golden_file.is_file() else None
            if gold:
                rows = score_callouts(spec, gold)
                out["callout_score"] = summarize(rows)
                out["callout_table"] = markdown_table(name, rows)
            thick = spec.thicknesses
            out["thickness_status"] = {
                k: getattr(thick, k).status.value
                for k in ("base_thickness", "lug_depth", "shank_lug_depth", "recess_depth")
            }
    out["user_actions"] = actions
    out["seconds"] = round(time.time() - t0, 1)
    out["pid"] = pid
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-rhino", action="store_true")
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--size", default="US M 9", help="shoe size used to scale every sample")
    ap.add_argument("--json", type=Path, help="write non-confidential results here")
    a = ap.parse_args(argv)
    names = sorted(
        p.name
        for p in (SAMPLES_DIR.glob("*") if SAMPLES_DIR.is_dir() else [])
        if p.is_file() and p.suffix.lower() in DRAWING_TYPES
    )
    if not names:
        print(f"no drawings found in {SAMPLES_DIR}")
        return 1
    app = create_app(ROOT / "outputs" / "projects")
    results = []
    with TestClient(app) as c:
        for name in names:
            if a.only and not any(o in name for o in a.only):
                continue
            r = run_one(c, name, a.size, rhino=not a.no_rhino)
            table = r.pop("callout_table", None)
            print(json.dumps(r, indent=1))
            if table:
                print(table)
            results.append(r if not r["confidential"] else {k: r[k] for k in r if k != "pid"})
    if a.json:
        a.json.write_text(
            json.dumps([r for r in results if not r["confidential"]], indent=1), encoding="utf-8"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
