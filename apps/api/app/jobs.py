"""
jobs.py — in-memory job store with per-principal isolation.

H4 fix: every job is owned by the principal (family member) who created it.
Reads are scoped to the owner; there is no cross-principal cache hit. For the
family deployment an in-memory store is fine; swap for Postgres on the host by
keeping the same interface and adding an owner column + WHERE owner = :sub.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from threading import Lock


@dataclass
class Job:
    id: str
    owner: str            # principal.subject — the isolation key (H4)
    kind: str             # ebook | audio | video
    status: str           # received | processing | complete | failed
    created_at: str
    source_label: str = ""
    result_markdown: str | None = None
    error: str | None = None
    meta: dict = field(default_factory=dict)


class JobStore:
    def __init__(self) -> None:
        self._jobs: dict[str, Job] = {}
        self._lock = Lock()

    def create(self, owner: str, kind: str, source_label: str = "") -> Job:
        job = Job(
            id=uuid.uuid4().hex[:12],
            owner=owner,
            kind=kind,
            status="received",
            created_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            source_label=source_label,
        )
        with self._lock:
            self._jobs[job.id] = job
        return job

    def get(self, job_id: str, owner: str) -> Job | None:
        """Return the job ONLY if it belongs to this principal (H4)."""
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or job.owner != owner:
                return None
            return job

    def list_for(self, owner: str) -> list[dict]:
        with self._lock:
            return [
                {k: v for k, v in asdict(j).items() if k != "result_markdown"}
                for j in self._jobs.values()
                if j.owner == owner
            ]

    def update(self, job_id: str, owner: str, **fields) -> Job | None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or job.owner != owner:
                return None
            for k, v in fields.items():
                setattr(job, k, v)
            return job


store = JobStore()
