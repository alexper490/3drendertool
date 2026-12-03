"""Projects on disk under outputs/projects/<id>/ (git-ignored).

<id>/project.json      name, created, files[], active file, settings
<id>/files/            uploads (originals, never modified)
<id>/ingest/<fid>/     page previews per file
<id>/extract/<fid>/    `sole2cad extract` output per file
<id>/spec.json         the spec being reviewed (+ spec_meta.json: version)
<id>/export/           `sole2cad build` output
<id>/ai_log.jsonl      what was sent to Claude (only if AI reading was used)
"""

from __future__ import annotations

import json
import re
import shutil
import threading
import time
import uuid
from pathlib import Path

from ..config import Config
from ..ingest import ingest
from ..ingest.pdf import pdf_metadata
from ..ingest.sniff import is_confidential, sniff
from ..spec import Spec, load_spec, save_spec

_ID = re.compile(r"^[a-f0-9]{12}$")


class NotFound(Exception):
    pass


class Conflict(Exception):
    pass


def safe_name(name: str) -> str:
    name = Path(name).name
    name = re.sub(r"[^A-Za-z0-9._ -]+", "_", name).strip(" .") or "file"
    return name[:120]


class ProjectStore:
    def __init__(self, root: Path, cfg: Config):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.cfg = cfg
        self._locks: dict[str, threading.Lock] = {}

    # ------------------------------------------------------------------ basics
    def lock(self, pid: str) -> threading.Lock:
        return self._locks.setdefault(pid, threading.Lock())

    def path(self, pid: str) -> Path:
        if not _ID.match(pid or ""):
            raise NotFound(pid)
        p = self.root / pid
        if not (p / "project.json").is_file():
            raise NotFound(pid)
        return p

    def read(self, pid: str) -> dict:
        return json.loads((self.path(pid) / "project.json").read_text(encoding="utf-8"))

    def write(self, pid: str, data: dict) -> None:
        p = self.path(pid) / "project.json"
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        tmp.replace(p)

    def create(self, name: str) -> dict:
        pid = uuid.uuid4().hex[:12]
        d = self.root / pid
        (d / "files").mkdir(parents=True)
        data = {
            "id": pid,
            "name": name or "untitled",
            "created": time.time(),
            "files": [],
            "active_file": None,
            "settings": {"ai_enabled": False},
            "ai_consent": {},
        }
        (d / "project.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
        return data

    def list(self) -> list[dict]:
        out = []
        for d in sorted(self.root.iterdir()):
            if (d / "project.json").is_file():
                try:
                    out.append(json.loads((d / "project.json").read_text(encoding="utf-8")))
                except json.JSONDecodeError:
                    continue
        return sorted(out, key=lambda p: -p.get("created", 0))

    def delete(self, pid: str) -> None:
        p = self.path(pid)
        shutil.rmtree(p)
        self._locks.pop(pid, None)

    # ------------------------------------------------------------------ files
    def add_file(
        self, pid: str, filename: str, data: bytes, confidential_user: bool = False
    ) -> dict:
        d = self.path(pid)
        name = safe_name(filename)
        target = d / "files" / name
        i = 1
        while target.exists():
            target = d / "files" / f"{Path(name).stem}_{i}{Path(name).suffix}"
            i += 1
        target.write_bytes(data)
        kind = sniff(target)
        if kind == "unknown":
            target.unlink()
            raise ValueError(f"{filename}: unsupported file type (PDF, TIFF, PNG, JPG, HEIC)")
        meta = pdf_metadata(target) if kind == "pdf" else {}
        auto = is_confidential(target, self.cfg.confidential_patterns, meta)
        fid = uuid.uuid4().hex[:8]
        res = ingest(target, self.cfg, d / "ingest" / fid)
        entry = {
            "id": fid,
            "name": target.name,
            "original_name": filename,
            "kind": kind,
            "bytes": len(data),
            "pages": res.source.pages,
            "page_classes": res.source.page_classes,
            # a pattern match can never be switched off; the user may add the flag to any file
            "confidential_auto": auto,
            "confidential": bool(auto or confidential_user),
        }
        proj = self.read(pid)
        proj["files"].append(entry)
        if proj["active_file"] is None:
            proj["active_file"] = fid
        self.write(pid, proj)
        return entry

    def file(self, pid: str, fid: str) -> tuple[dict, Path]:
        proj = self.read(pid)
        for f in proj["files"]:
            if f["id"] == fid:
                return f, self.path(pid) / "files" / f["name"]
        raise NotFound(fid)

    def set_confidential(self, pid: str, fid: str, value: bool) -> dict:
        proj = self.read(pid)
        for f in proj["files"]:
            if f["id"] == fid:
                if f["confidential_auto"] and not value:
                    raise Conflict(
                        f"{f['name']} matches a confidential pattern and cannot be un-flagged"
                    )
                f["confidential"] = bool(value or f["confidential_auto"])
                self.write(pid, proj)
                return f
        raise NotFound(fid)

    # ------------------------------------------------------------------ spec
    def spec_path(self, pid: str) -> Path:
        return self.path(pid) / "spec.json"

    def spec_version(self, pid: str) -> int:
        m = self.path(pid) / "spec_meta.json"
        return json.loads(m.read_text(encoding="utf-8"))["version"] if m.is_file() else 0

    def load_spec(self, pid: str) -> tuple[Spec, int]:
        p = self.spec_path(pid)
        if not p.is_file():
            raise NotFound("spec (run extract first)")
        return load_spec(p), self.spec_version(pid)

    def save_spec(self, pid: str, spec: Spec, expected_version: int | None = None) -> int:
        cur = self.spec_version(pid)
        if expected_version is not None and expected_version != cur:
            raise Conflict(
                f"spec changed on the server (version {cur}, you edited {expected_version}); reload"
            )
        save_spec(spec, self.spec_path(pid))
        new = cur + 1
        (self.path(pid) / "spec_meta.json").write_text(
            json.dumps({"version": new, "saved": time.time()}), encoding="utf-8"
        )
        return new
