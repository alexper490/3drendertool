"""Web API: full flow on the synthetic drawing, edits with version checks, export gate,
zip contents, delete, and the AI confidentiality guarantees (no network involved)."""

import io
import time
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from sole2cad.api import ai as ai_mod
from sole2cad.api import create_app


def _wait(c, job, timeout=300):
    t0 = time.time()
    while time.time() - t0 < timeout:
        j = c.get(f"/api/jobs/{job['id']}").json()
        if j["status"] in ("done", "error"):
            assert j["status"] == "done", j.get("detail") or j.get("error")
            return j
        time.sleep(0.3)
    raise TimeoutError(job)


@pytest.fixture()
def client(tmp_path):
    app = create_app(tmp_path / "projects", web_dist=tmp_path / "nodist")
    with TestClient(app) as c:
        yield c


def _project_with_file(c, path, name=None):
    pid = c.post("/api/projects", data={"name": "t"}).json()["id"]
    with open(path, "rb") as fh:
        r = c.post(
            f"/api/projects/{pid}/files",
            files={"files": (name or path.name, fh, "application/octet-stream")},
        )
    assert r.status_code == 200, r.text
    return pid, r.json()[0]


def test_full_flow(client, synthetic):
    c = client
    _, files, _ = synthetic
    pid, f = _project_with_file(c, files[150])
    assert f["pages"] == 1 and not f["confidential"]
    assert c.get(f"/api/projects/{pid}/files/{f['id']}/pages/0").status_code == 200

    _wait(c, c.post(f"/api/projects/{pid}/extract", json={"file_id": f["id"], "size": None}).json())
    r = c.get(f"/api/projects/{pid}/spec")
    body, etag = r.json(), r.headers["etag"]
    assert body["spec"]["outline"] is not None
    assert "scale" in body["required_missing"]  # no size / scale given yet

    # export gate
    assert c.post(f"/api/projects/{pid}/build", json={}).status_code == 422

    # edit a value (confirmed, manual) with the current version
    r = c.post(
        f"/api/projects/{pid}/spec/value",
        json={"path": "thicknesses.base_thickness", "value": 2.5},
        headers={"If-Match": etag},
    )
    assert r.status_code == 200
    sv = r.json()["spec"]["thicknesses"]["base_thickness"]
    assert (
        sv["value"] == 2.5
        and sv["status"] == "confirmed"
        and sv["provenance"][0]["method"] == "manual"
    )
    # stale version -> 409 (no lost edits)
    assert (
        c.post(
            f"/api/projects/{pid}/spec/value",
            json={"path": "thicknesses.lug_depth", "value": 4},
            headers={"If-Match": etag},
        ).status_code
        == 409
    )

    # scale by known length
    r = c.post(f"/api/projects/{pid}/scale", json={"mode": "length", "length_mm": 285})
    assert r.status_code == 200
    spec = r.json()["spec"]
    assert spec["outline"]["measures"]["overall_length"]["value"] == pytest.approx(285, abs=0.01)
    assert r.json()["required_missing"] == []

    # PUT the whole spec (as the editor does), with schema validation
    v = r.json()["version"]
    bad = dict(spec, bogus=1)
    assert (
        c.put(
            f"/api/projects/{pid}/spec", json={"spec": bad}, headers={"If-Match": f'"{v}"'}
        ).status_code
        == 422
    )
    spec["tread"]["lugs"] = spec["tread"]["lugs"][:-1]  # delete one lug
    r = c.put(f"/api/projects/{pid}/spec", json={"spec": spec}, headers={"If-Match": f'"{v}"'})
    assert r.status_code == 200 and len(r.json()["spec"]["tread"]["lugs"]) == 11

    j = _wait(c, c.post(f"/api/projects/{pid}/build", json={}).json())
    assert j["result"]["ok"] and j["result"]["lugs_ok"] == 11
    ex = c.get(f"/api/projects/{pid}/exports").json()
    assert "sole2cad.3dm" in ex["files"] and ex["validation"]["ok"]

    z = c.get(f"/api/projects/{pid}/exports/zip?types=3dm,step,script")
    names = set(zipfile.ZipFile(io.BytesIO(z.content)).namelist())
    assert {
        "sole2cad.3dm",
        "outsole.step",
        "build_in_rhino.py",
        "build_params.json",
        "spec.json",
    } <= names
    assert "outsole.stl" not in names

    # the edited value reached the CAD files
    import json

    import rhino3dm

    zf = zipfile.ZipFile(io.BytesIO(z.content))
    params = json.loads(zf.read("build_params.json"))["params"]
    assert params["base_thickness"] == 2.5
    tmp3dm = io.BytesIO(zf.read("sole2cad.3dm"))
    m = rhino3dm.File3dm.FromByteArray(tmp3dm.getvalue())
    assert json.loads(m.Strings["sole2cad.build_params"])["base_thickness"] == 2.5

    # delete really deletes
    assert c.delete(f"/api/projects/{pid}").status_code == 200
    assert c.get(f"/api/projects/{pid}").status_code == 404


def test_confidential_file_never_sent_even_with_ai_on(client, synthetic, monkeypatch):
    """A file matching the default confidential pattern is refused by the backend even with the toggle on, consent attempted,
    and an API key present; the API client is never constructed."""
    c = client
    _, files, _ = synthetic
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-not-used")
    pid, f = _project_with_file(c, files[150], name="Confidential_test.png")
    assert f["confidential"] and f["confidential_auto"]
    # cannot be un-flagged
    assert (
        c.patch(f"/api/projects/{pid}/files/{f['id']}", json={"confidential": False}).status_code
        == 409
    )
    _wait(c, c.post(f"/api/projects/{pid}/extract", json={"file_id": f["id"]}).json())
    assert c.put(f"/api/projects/{pid}/settings", json={"ai_enabled": True}).json()["ai_enabled"]

    for route in ("plan", "consent", "read"):
        r = c.post(f"/api/projects/{pid}/ai/{route}", json={"file_id": f["id"]})
        assert r.status_code == 403, (route, r.text)
        assert r.json()["detail"]["code"] == "confidential"

    # direct call into the module, with a client factory that would record any use
    called = []
    store = c.app.state.store
    with pytest.raises(ai_mod.ConfidentialRefused):
        ai_mod.read_callouts(store, pid, f["id"], client_factory=lambda: called.append(1))
    assert called == []
    assert not (store.path(pid) / "ai_log.jsonl").exists()


def test_user_flag_also_blocks(client, synthetic, monkeypatch):
    c = client
    _, files, _ = synthetic
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-not-used")
    pid, f = _project_with_file(c, files[150])
    c.patch(f"/api/projects/{pid}/files/{f['id']}", json={"confidential": True})
    c.put(f"/api/projects/{pid}/settings", json={"ai_enabled": True})
    assert c.post(f"/api/projects/{pid}/ai/read", json={"file_id": f["id"]}).status_code == 403


def test_ai_flow_with_fake_client(client, synthetic, monkeypatch):
    """Non-confidential file: off by default, consent required, then results land as llm/estimated
    and the send is logged. Uses a fake client (no network)."""
    c = client
    _, files, _ = synthetic
    pid, f = _project_with_file(c, files[150])
    _wait(c, c.post(f"/api/projects/{pid}/extract", json={"file_id": f["id"]}).json())
    store = c.app.state.store
    with pytest.raises(ai_mod.AIDisabled):  # off by default
        ai_mod.read_callouts(store, pid, f["id"], client_factory=lambda: None)
    c.put(f"/api/projects/{pid}/settings", json={"ai_enabled": True})
    with pytest.raises(ai_mod.ConsentRequired) as ei:
        ai_mod.read_callouts(store, pid, f["id"], client_factory=lambda: None)
    plan = ei.value.plan
    assert plan["crop_count"] > 0 and "not the full sheet" in plan["what"]
    ai_mod.record_consent(store, pid, f["id"])

    spec, _ = store.load_spec(pid)
    first = spec.callouts[0].id

    class FakeResp:
        stop_reason = "end_turn"
        parsed_output = ai_mod.Readings(
            readings=[
                ai_mod.Reading(
                    callout_id=first,
                    text="5mm lug depth",
                    field="thicknesses.lug_depth",
                    value=5.0,
                    unit="mm",
                    material=None,
                    confidence=0.8,
                )
            ]
        )

    class FakeClient:
        class beta:  # noqa: N801
            class messages:  # noqa: N801
                calls = []

                @classmethod
                def parse(cls, **kw):
                    cls.calls.append(kw)
                    return FakeResp()

    res = ai_mod.read_callouts(store, pid, f["id"], client_factory=lambda: FakeClient)
    assert res["applied"] == ["thicknesses.lug_depth"]
    kw = FakeClient.beta.messages.calls[0]
    assert kw["model"] == "claude-opus-5-5"
    images = [b for b in kw["messages"][0]["content"] if b["type"] == "image"]
    assert 0 < len(images) <= ai_mod.MAX_CROPS
    spec, _ = store.load_spec(pid)
    lv = spec.thicknesses.lug_depth
    assert (
        lv.value == 5.0
        and lv.status.value == "estimated"
        and lv.provenance[0].method.value == "llm"
    )
    assert (store.path(pid) / "ai_log.jsonl").read_text().count("crop_count") == 1


def test_non_local_client_rejected(tmp_path):
    app = create_app(tmp_path / "p", web_dist=tmp_path / "nodist")
    with TestClient(app, client=("192.168.1.20", 5000)) as c:
        assert c.get("/api/health").status_code == 403


def test_estimate_missing_fills_gate_and_keeps_confirmed(client, synthetic):
    c = client
    _, files, _ = synthetic
    pid, f = _project_with_file(c, files[150])
    _wait(c, c.post(f"/api/projects/{pid}/extract", json={"file_id": f["id"], "size": None}).json())
    body = c.get(f"/api/projects/{pid}/spec").json()
    assert body["required_missing"]  # scale / base thickness not on the drawing
    read_before = {
        k: v["value"]
        for k, v in body["spec"]["thicknesses"].items()
        if k != "extras" and v["status"] != "missing"
    }

    # a value the user typed must survive
    etag = c.get(f"/api/projects/{pid}/spec").headers["etag"]
    c.post(
        f"/api/projects/{pid}/spec/value",
        json={"path": "thicknesses.wall_thickness", "value": 2.7},
        headers={"If-Match": etag},
    )

    r = c.post(f"/api/projects/{pid}/estimate")
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["required_missing"] == []
    paths = {x["path"] for x in out["filled"]}
    th = out["spec"]["thicknesses"]
    assert "thicknesses.wall_thickness" not in paths and th["wall_thickness"]["value"] == 2.7
    for k, v in read_before.items():  # values read from the drawing are not replaced
        assert th[k]["value"] == v, k
    for k in ("base_thickness", "lug_depth", "shank_lug_depth", "recess_depth"):
        sv = th[k]
        assert sv["value"] is not None and sv["status"] in ("estimated", "confirmed"), k
    est = [
        k
        for k in th
        if k != "extras" and th[k]["provenance"] and th[k]["provenance"][0]["method"] == "estimate"
    ]
    assert est and all(th[k]["status"] == "estimated" for k in est)
    assert 2.0 <= th["base_thickness"]["value"] <= 4.0
    sp = out["spec"]["side_profile"]
    assert all(sp[k]["value"] is not None for k in ("heel_stack", "forefoot_stack", "drop"))

    # estimates follow later edits when run again: shank lugs track the typed lug depth
    etag = c.get(f"/api/projects/{pid}/spec").headers["etag"]
    c.post(
        f"/api/projects/{pid}/spec/value",
        json={"path": "thicknesses.lug_depth", "value": 6},
        headers={"If-Match": etag},
    )
    th2 = c.post(f"/api/projects/{pid}/estimate").json()["spec"]["thicknesses"]
    if th["shank_lug_depth"]["provenance"][0]["method"] == "estimate":
        assert th2["shank_lug_depth"]["value"] == 4.5

    # and the result builds
    j = _wait(c, c.post(f"/api/projects/{pid}/build", json={}).json())
    assert j["result"]["ok"]


@pytest.mark.skipif(
    __import__("sys").platform != "win32", reason="relies on Windows refusing to delete open files"
)
def test_ephemeral_sessions_cleanup(tmp_path, monkeypatch):
    """Nothing is saved: stale session folders are removed, a live one (lock held) is kept."""
    import tempfile

    from sole2cad import cli

    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    dead = tmp_path / (cli.SESSION_PREFIX + "dead")
    (dead / "p1").mkdir(parents=True)
    (dead / ".lock").write_text("")
    live = tmp_path / (cli.SESSION_PREFIX + "live")
    (live / "p2").mkdir(parents=True)
    with open(live / ".lock", "w"):
        cli._clean_stale_sessions()
        assert not dead.exists()
        assert (live / "p2").is_dir()
    app = create_app(live, web_dist=tmp_path / "nodist", ephemeral=True)
    with TestClient(app) as c:
        assert c.get("/api/config").json()["ephemeral"] is True


def test_open_in_rhino_copies_and_launches(client, synthetic, tmp_path, monkeypatch):
    """The button copies the build out of the temporary session and starts Rhino on it."""
    import subprocess

    from sole2cad import rhino

    c = client
    _, files, _ = synthetic
    pid, f = _project_with_file(c, files[150])
    assert c.post(f"/api/projects/{pid}/open-rhino").status_code in (404, 409)  # not built yet
    _wait(
        c,
        c.post(f"/api/projects/{pid}/extract", json={"file_id": f["id"], "size": "US M 9"}).json(),
    )
    c.post(f"/api/projects/{pid}/estimate")
    _wait(c, c.post(f"/api/projects/{pid}/build", json={}).json())

    launched = []
    monkeypatch.setattr(rhino, "find_rhino", lambda: tmp_path / "Rhino.exe")
    monkeypatch.setattr(rhino, "rhino_folder_for", lambda name: tmp_path / "docs" / name)
    monkeypatch.setattr(subprocess, "Popen", lambda cmd, **kw: launched.append(cmd))
    r = c.post(f"/api/projects/{pid}/open-rhino")
    assert r.status_code == 200, r.text
    dest = Path(r.json()["folder"])
    assert (dest / "sole2cad.3dm").is_file() and (dest / "build_in_rhino.py").is_file()
    assert (dest / "spec.json").is_file() and (dest / "build_params.json").is_file()
    cmd = launched[0]
    assert (
        "Rhino.exe" in cmd and "build_in_rhino.py" in cmd and cmd.rstrip().endswith('sole2cad.3dm"')
    )


def test_hosted_mode_isolates_visitors_and_gates_access(tmp_path, synthetic):
    """Public deployment: each browser session sees only its own projects, the access code is
    enforced, Rhino features are off, and CORS lets the Vercel frontend call the API."""
    app = create_app(
        tmp_path / "p",
        web_dist=tmp_path / "nodist",
        hosted=True,
        access_code="letmein",
        allowed_origins=["https://example.vercel.app"],
    )
    a = {"X-Session": "a" * 32, "X-Access-Code": "letmein"}
    b = {"X-Session": "b" * 32, "X-Access-Code": "letmein"}
    _, files, _ = synthetic
    with TestClient(app) as c:
        cfg = c.get("/api/config").json()  # open: the frontend needs it to show the gate
        assert cfg["hosted"] and cfg["access_code_required"] and cfg["rhino"] == ""
        assert c.get("/api/projects", headers={"X-Session": "a" * 32}).status_code == 401
        assert c.get("/api/projects", headers={"X-Access-Code": "letmein"}).status_code == 401
        pid = c.post("/api/projects", data={"name": "A"}, headers=a).json()["id"]
        with open(files[150], "rb") as fh:
            r = c.post(f"/api/projects/{pid}/files", files={"files": ("s.png", fh)}, headers=a)
        fid = r.json()[0]["id"]
        assert [p["id"] for p in c.get("/api/projects", headers=a).json()] == [pid]
        assert c.get("/api/projects", headers=b).json() == []  # B never sees A's project
        assert c.get(f"/api/projects/{pid}", headers=b).status_code == 404
        assert c.get(f"/api/projects/{pid}/files/{fid}/pages/0", headers=b).status_code == 404
        assert c.delete(f"/api/projects/{pid}", headers=b).status_code == 404
        # links / <img> use query parameters instead of headers
        q = f"?sid={'a' * 32}&code=letmein"
        assert c.get(f"/api/projects/{pid}/files/{fid}/pages/0{q}").status_code == 200
        job = c.post(
            f"/api/projects/{pid}/extract", json={"file_id": fid, "size": "US M 9"}, headers=a
        ).json()
        assert c.get(f"/api/jobs/{job['id']}", headers=b).status_code == 404
        # extract and build run in the separate worker process in hosted mode
        t0 = time.time()
        while (j := c.get(f"/api/jobs/{job['id']}", headers=a).json())["status"] not in (
            "done",
            "error",
        ):
            assert time.time() - t0 < 300
            time.sleep(0.5)
        assert j["status"] == "done", j["error"]
        assert c.post(f"/api/projects/{pid}/estimate", headers=a).json()["required_missing"] == []
        bj = c.post(f"/api/projects/{pid}/build", json={}, headers=a).json()
        while (j := c.get(f"/api/jobs/{bj['id']}", headers=a).json())["status"] not in (
            "done",
            "error",
        ):
            assert time.time() - t0 < 600
            time.sleep(0.5)
        assert j["status"] == "done" and j["result"]["ok"], j["error"]
        assert c.post(f"/api/projects/{pid}/open-rhino", headers=a).status_code == 403
        assert c.post(f"/api/projects/{pid}/verify-rhino", headers=a).status_code == 403
        pre = c.options(
            "/api/projects",
            headers={
                "Origin": "https://example.vercel.app",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "x-session,x-access-code",
            },
        )
        assert pre.status_code == 200
        assert pre.headers["access-control-allow-origin"] == "https://example.vercel.app"
        # refusals must carry CORS headers too, or the browser hides them from the app
        bad = c.get("/api/projects", headers={"Origin": "https://example.vercel.app"})
        assert bad.status_code == 401
        assert bad.headers.get("access-control-allow-origin") == "https://example.vercel.app"
