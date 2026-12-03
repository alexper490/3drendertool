"""Run heavy jobs (extract / build) in a separate, lower-priority worker process.

Used in hosted mode: on a small cloud instance a CAD build can take all the CPU, and with the
work in the web process the server stops answering health checks and the host restarts it
mid-build. In a child process with a lower priority the web server always gets the CPU it
needs, and it never imports the heavy CAD libraries itself (less memory).
"""

from __future__ import annotations

import multiprocessing as mp
import os
import threading
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

_pool: ProcessPoolExecutor | None = None
_lock = threading.Lock()


def _lower_priority() -> None:
    if hasattr(os, "nice"):
        try:
            os.nice(10)
        except OSError:
            pass


def _get_pool() -> ProcessPoolExecutor:
    global _pool
    with _lock:
        if _pool is None:
            _pool = ProcessPoolExecutor(
                max_workers=1, mp_context=mp.get_context("spawn"), initializer=_lower_priority
            )
        return _pool


def run(fn, *args):
    """Run a top-level function in the worker process and return its (picklable) result.
    If the worker died (e.g. out of memory), the pool is replaced and the error re-raised."""
    global _pool
    try:
        return _get_pool().submit(fn, *args).result()
    except Exception as exc:
        from concurrent.futures.process import BrokenProcessPool

        if isinstance(exc, BrokenProcessPool):
            with _lock:
                _pool = None
            raise RuntimeError(
                "the worker process stopped (most likely out of memory on this server)"
            ) from exc
        raise


# ---- job bodies (top-level so they can be sent to the worker)


def extract_job(path: str, outdir: str, cfg, opts) -> str:
    from ..pipeline import run_extract

    spec, _, _ = run_extract(Path(path), Path(outdir), cfg, opts)
    return spec.model_dump_json()


def build_job(spec_path: str, outdir: str, overrides: dict | None) -> dict:
    from ..build import run_build

    out = run_build(Path(spec_path), Path(outdir), overrides)
    v = out.result.validation
    return {
        "ok": bool(v.get("ok")),
        "volume_mm3": v.get("volume_mm3"),
        "min_wall_mm": v.get("min_wall_mm"),
        "lugs_ok": sum(x.status == "ok" for x in out.result.lugs),
        "lugs_total": len(out.result.lugs),
        "method": out.result.method,
    }
