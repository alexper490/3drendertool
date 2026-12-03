"""Launch the installed Rhino (8 or 9) to verify an export folder with tools/rhino_verify.py.

Rhino is started as `Rhino.exe /nosplash /runscript="-_RunPythonScript <script> -_Exit"`; the
script works on headless documents and writes rhino_check.json, then Rhino exits.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path


def find_rhino() -> Path | None:
    env = os.environ.get("SOLE2CAD_RHINO")
    if env and Path(env).is_file():
        return Path(env)
    try:
        import winreg

        for ver in ("9.0", "8.0"):
            for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
                try:
                    with winreg.OpenKey(hive, rf"SOFTWARE\McNeel\Rhinoceros\{ver}\Install") as k:
                        for name in ("ExePath", "Path"):
                            try:
                                v, _ = winreg.QueryValueEx(k, name)
                            except OSError:
                                continue
                            p = Path(v)
                            p = p if p.suffix.lower() == ".exe" else p / "Rhino.exe"
                            if p.is_file():
                                return p
                except OSError:
                    continue
    except ImportError:
        pass
    for ver in ("9", "8"):
        p = Path(rf"C:\Program Files\Rhino {ver}\System\Rhino.exe")
        if p.is_file():
            return p
    return None


def rhino_folder_for(project_name: str) -> Path:
    """Where 'Open in Rhino' puts the files: Documents/sole2cad/<project>_<time>. Rhino needs
    real files, and they must outlive the temporary web session so your Rhino work is kept."""
    import re

    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", project_name).strip("_") or "project"
    stamp = time.strftime("%Y%m%d-%H%M%S")
    return Path.home() / "Documents" / "sole2cad" / f"{safe}_{stamp}"


def open_in_rhino(export_dir: Path, dest: Path, result: Path | None = None) -> dict:
    """Copy an export folder to `dest` and open it in Rhino (interactive, not headless):
    the .3dm (curves, trace image, mesh preview) is opened and build_in_rhino.py runs on top of
    it, adding the editable NURBS outsole. Rhino keeps running after the server stops."""
    import shutil

    exe = find_rhino()
    if exe is None:
        raise RuntimeError("Rhino not found (set SOLE2CAD_RHINO to Rhino.exe)")
    model = export_dir / "sole2cad.3dm"
    if not model.is_file():
        raise FileNotFoundError("nothing built yet: press Build first")
    skip = shutil.ignore_patterns("rhino_check*.json", "*.3dmbak")
    shutil.copytree(export_dir, dest, ignore=skip, dirs_exist_ok=True)
    script = dest / "build_in_rhino.py"
    run = f'-_RunPythonScript ""{script}"" -_Zoom _All _Extents' if script.is_file() else ""
    cmd = f'"{exe}" /nosplash ' + (f'/runscript="{run}" ' if run else "") + f'"{dest / model.name}"'
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
        subprocess, "CREATE_NEW_PROCESS_GROUP", 0
    )
    env = {k: v for k, v in os.environ.items() if not k.startswith("SOLE2CAD_")}
    if result is not None:  # tests: the build script writes its summary here
        env["SOLE2CAD_RESULT"] = str(result)
    subprocess.Popen(cmd, cwd=str(dest), env=env, creationflags=flags, close_fds=True)
    return {"folder": str(dest), "model": str(dest / model.name), "rhino": str(exe)}


def verify_script() -> Path:
    return Path(__file__).resolve().parents[2] / "tools" / "rhino_verify.py"


def run_rhino_script(script: Path, out: Path, env_extra: dict, timeout: float = 600.0) -> dict:
    """Run a Python 3 script inside a fresh Rhino and return the JSON it writes to `out`."""
    exe = find_rhino()
    if exe is None:
        raise RuntimeError("Rhino not found (set SOLE2CAD_RHINO to Rhino.exe)")
    if out.exists():
        out.unlink()
    env = dict(os.environ, **{k: str(v) for k, v in env_extra.items()})
    cmd = f'"{exe}" /nosplash /runscript="-_RunPythonScript ""{script}"" -_Exit"'
    proc = subprocess.Popen(cmd, env=env)
    t0 = time.time()
    while time.time() - t0 < timeout:
        if out.exists():
            try:
                proc.wait(timeout=60)  # Rhino exits by itself after the script
            except subprocess.TimeoutExpired:
                proc.kill()
            break
        if proc.poll() is not None:
            time.sleep(1.0)
            if not out.exists():
                raise RuntimeError(
                    "Rhino exited without writing results (script error? see Rhino command history)"
                )
        time.sleep(1.0)
    else:
        proc.kill()
        raise TimeoutError(f"Rhino did not finish within {timeout:.0f}s")
    res = json.loads(out.read_text(encoding="utf-8"))
    res["rhino_exe"] = str(exe)
    return res


def run_rhino_verify(export_dir: Path, timeout: float = 600.0) -> dict:
    export_dir = export_dir.resolve()
    out = export_dir / "rhino_check.json"
    res = run_rhino_script(
        verify_script(),
        out,
        {"SOLE2CAD_EXPORT_DIR": export_dir, "SOLE2CAD_CHECK_OUT": out},
        timeout,
    )
    out.write_text(json.dumps(res, indent=2), encoding="utf-8")
    _inject_report(export_dir, res)
    return res


def _inject_report(export_dir: Path, res: dict) -> None:
    rep = export_dir / "export_report.html"
    if not rep.is_file():
        return
    import html

    s = rep.read_text(encoding="utf-8")
    block = (
        "<div id='rhino-check'><h2>Rhino check</h2><pre>"
        + html.escape(json.dumps(res.get("summary", res), indent=2))
        + "</pre><details><summary>full rhino_check.json</summary><pre>"
        + html.escape(json.dumps(res, indent=2))
        + "</pre></details></div>"
    )
    marker_start = "<div id='rhino-check'>"
    if marker_start in s:
        a = s.index(marker_start)
        b = s.index("</div>", s.index("</details>", a)) + len("</div>")
        s = s[:a] + block + s[b:]
    else:
        s = s.replace("</body>", block + "</body>")
    rep.write_text(s, encoding="utf-8")
