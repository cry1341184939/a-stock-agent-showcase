from __future__ import annotations

import threading
from contextlib import contextmanager
import uuid
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

from .security_models import WriteJob

try:
    import msvcrt
except ImportError:  # pragma: no cover
    msvcrt = None

try:
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None


class SingleWriterQueue:
    def __init__(self, store, owner_id="", lease_seconds=60):
        self.store = store
        self.owner_id = str(owner_id or "writer_" + uuid.uuid4().hex)
        self.lease_seconds = max(1, int(lease_seconds))
        self._locks = {}
        self._guard = threading.RLock()
        self._idempotency = {}
        self._reload_idempotency()
        with self._queue_lock():
            self._recover_stale_running()

    def _reload_idempotency(self):
        with self._guard:
            self._idempotency = {}
            for value in self.store.list("write_jobs"):
                key = str(value.get("idempotency_key") or "")
                if key:
                    self._idempotency[key] = value

    @contextmanager
    def _queue_lock(self):
        """用跨进程文件锁串行化认领和提交，避免双写。"""
        store_root = getattr(self.store, "root", None)
        if store_root is not None:
            lock_path = Path(store_root) / "write_queue.lock"
        else:
            store_path = Path(
                getattr(self.store, "path", "repair_agent.db")
            )
            lock_path = store_path.parent / (
                store_path.stem + ".write_queue.lock"
            )
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with self._guard:
            with lock_path.open("a+b") as handle:
                if handle.tell() == 0:
                    handle.write(b"\0")
                    handle.flush()
                handle.seek(0)
                locked = False
                try:
                    if msvcrt is not None:
                        msvcrt.locking(
                            handle.fileno(),
                            msvcrt.LK_LOCK,
                            1,
                        )
                    elif fcntl is not None:
                        fcntl.flock(
                            handle.fileno(),
                            fcntl.LOCK_EX,
                        )
                    locked = True
                    yield
                finally:
                    if locked:
                        if msvcrt is not None:
                            handle.seek(0)
                            msvcrt.locking(
                                handle.fileno(),
                                msvcrt.LK_UNLCK,
                                1,
                            )
                        elif fcntl is not None:
                            fcntl.flock(
                                handle.fileno(),
                                fcntl.LOCK_UN,
                            )

    def _lock(self, domain):
        with self._guard:
            return self._locks.setdefault(domain, threading.Lock())

    def _save(self, job):
        payload = job.to_dict()
        self.store.save("write_jobs", job.job_id, payload)
        if job.idempotency_key:
            with self._guard:
                self._idempotency[job.idempotency_key] = payload

    def _now(self):
        return datetime.now().astimezone()

    def _recover_stale_running(self):
        now = self._now()
        for key, value in list(self._idempotency.items()):
            if str(value.get("status") or "") != "running":
                continue
            expires = str(value.get("lease_expires_at") or "")
            expired = True
            if expires:
                try:
                    parsed = datetime.fromisoformat(expires)
                    if parsed.tzinfo is None:
                        parsed = parsed.replace(
                            tzinfo=now.tzinfo
                        )
                    expired = parsed <= now
                except ValueError:
                    expired = True
            if not expired:
                continue
            job = WriteJob(**{
                field: item
                for field, item in value.items()
                if field != "schema_version"
            })
            recovered = replace(
                job,
                status="unknown",
                result={
                    "mayHaveWritten": True,
                    "recovered": True,
                    "reason": (
                        "stale_running_job_requires_reconciliation"
                    ),
                },
                lease_owner="",
                lease_expires_at="",
                updated_at=now.isoformat(timespec="seconds"),
            )
            self._save(recovered)

    def run(self, job, executor):
        with self._queue_lock():
            self._reload_idempotency()
            return self._run_locked(job, executor)

    def _run_locked(self, job, executor):
        with self._guard:
            existing = self._idempotency.get(job.idempotency_key)
        if existing is not None:
            payload = {k: v for k, v in existing.items() if k != "schema_version"}
            return type(job)(**payload)
        lock = self._lock(job.resource_domain)
        with lock:
            with self._guard:
                existing = self._idempotency.get(job.idempotency_key)
            if existing is not None:
                payload = {
                    k: v for k, v in existing.items()
                    if k != "schema_version"
                }
                return type(job)(**payload)
            now = datetime.now().astimezone().isoformat(timespec="seconds")
            running = replace(
                job,
                status="running",
                attempt=int(job.attempt or 0) + 1,
                created_at=job.created_at or now,
                updated_at=now,
                lease_owner=self.owner_id,
                lease_expires_at=(
                    self._now() + timedelta(
                        seconds=self.lease_seconds
                    )
                ).isoformat(timespec="seconds"),
            )
            self._save(running)
            try:
                result = dict(executor(running) or {})
            except Exception as exc:
                unknown = replace(
                    running,
                    status="unknown",
                    result={
                        "mayHaveWritten": True,
                        "errorType": type(exc).__name__,
                        "error": str(exc)[:160],
                    },
                    updated_at=datetime.now().astimezone().isoformat(
                        timespec="seconds"
                    ),
                    lease_owner="",
                    lease_expires_at="",
                )
                self._save(unknown)
                return unknown
            committed = replace(
                running,
                status="committed",
                result=result,
                updated_at=datetime.now().astimezone().isoformat(
                    timespec="seconds"
                ),
                lease_owner="",
                lease_expires_at="",
            )
            self._save(committed)
            return committed

    def reconcile(self, job_id, committed, result=None, reason=""):
        with self._queue_lock():
            self._reload_idempotency()
            return self._reconcile_locked(
                job_id,
                committed,
                result=result,
                reason=reason,
            )

    def _reconcile_locked(self, job_id, committed, result=None, reason=""):
        job = None
        for value in self.store.list("write_jobs"):
            if str(value.get("job_id") or "") == str(job_id):
                job = WriteJob(**{
                    field: item
                    for field, item in value.items()
                    if field != "schema_version"
                })
                break
        if job is None:
            raise KeyError("write_job_not_found")
        if job.status != "unknown":
            raise ValueError("write_job_not_unknown")
        resolved = replace(
            job,
            status="committed" if committed else "failed",
            result={
                **dict(job.result or {}),
                "reconciled": True,
                "reconcileReason": str(reason or ""),
                **dict(result or {}),
            },
            updated_at=self._now().isoformat(timespec="seconds"),
        )
        self._save(resolved)
        return resolved


__all__ = ["SingleWriterQueue"]
