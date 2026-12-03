"""Background jobs (extract / build / AI read) on one worker thread, with progress for
polling (GET /jobs/{id}) or SSE (GET /jobs/{id}/events)."""

from __future__ import annotations

import threading
import time
import traceback
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field


@dataclass
class Job:
    id: str
    kind: str
    project: str
    status: str = "queued"  # queued | running | done | error
    progress: float = 0.0
    message: str = "queued"
    error: str | None = None
    detail: str | None = None
    result: dict = field(default_factory=dict)
    created: float = field(default_factory=time.time)
    finished: float | None = None

    def view(self) -> dict:
        d = asdict(self)
        d["elapsed_s"] = round((self.finished or time.time()) - self.created, 1)
        return d


class JobManager:
    def __init__(self, workers: int = 1):
        self.pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="sole2cad-job")
        self.jobs: dict[str, Job] = {}
        self._lock = threading.Lock()

    def submit(self, kind: str, project: str, fn: Callable[[Job], dict]) -> Job:
        job = Job(uuid.uuid4().hex[:10], kind, project)
        with self._lock:
            self.jobs[job.id] = job

        def run():
            job.status, job.message, job.progress = "running", f"{kind} running", 0.05
            try:
                job.result = fn(job) or {}
                job.status, job.progress, job.message = "done", 1.0, f"{kind} finished"
            except Exception as exc:  # surfaced to the UI with a readable message
                job.status = "error"
                job.error = f"{exc.__class__.__name__}: {exc}"
                job.detail = traceback.format_exc()
                job.message = f"{kind} failed"
            finally:
                job.finished = time.time()

        self.pool.submit(run)
        return job

    def get(self, jid: str) -> Job | None:
        return self.jobs.get(jid)

    def active(self, project: str) -> list[Job]:
        return [
            j
            for j in self.jobs.values()
            if j.project == project and j.status in ("queued", "running")
        ]
