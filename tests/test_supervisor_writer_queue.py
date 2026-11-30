from __future__ import annotations

import sys
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = ROOT / "agent-workspace"
if str(WORKSPACE) not in sys.path:
    sys.path.insert(0, str(WORKSPACE))

from harness.supervisor.security_models import WriteJob
from harness.supervisor.security_store import SecurityStore
from harness.supervisor.writer_queue import SingleWriterQueue


class WriterQueueTests(unittest.TestCase):
    def test_same_domain_is_serialized(self):
        with TemporaryDirectory() as temp:
            queue = SingleWriterQueue(SecurityStore(Path(temp)))
            active = 0
            max_active = 0
            lock = threading.Lock()

            def writer(job):
                nonlocal active, max_active
                with lock:
                    active += 1
                    max_active = max(max_active, active)
                time.sleep(0.03)
                with lock:
                    active -= 1
                return {"ok": True}

            jobs = [
                WriteJob("job_1", "ledger", "key_1", "sha256:a"),
                WriteJob("job_2", "ledger", "key_2", "sha256:b"),
            ]
            threads = [
                threading.Thread(target=queue.run, args=(job, writer))
                for job in jobs
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            self.assertEqual(max_active, 1)

    def test_duplicate_idempotency_key_returns_committed_job(self):
        with TemporaryDirectory() as temp:
            queue = SingleWriterQueue(SecurityStore(Path(temp)))
            calls = []

            def writer(job):
                calls.append(job.idempotency_key)
                return {"ok": True}

            first = queue.run(
                WriteJob("job_1", "ledger", "same-key", "sha256:a"),
                writer,
            )
            second = queue.run(
                WriteJob("job_2", "ledger", "same-key", "sha256:a"),
                writer,
            )
            self.assertEqual(first.status, "committed")
            self.assertEqual(second.status, "committed")
            self.assertEqual(second.job_id, "job_1")
            self.assertEqual(calls, ["same-key"])

    def test_new_writer_instance_reloads_idempotency_before_claim(self):
        with TemporaryDirectory() as temp:
            store = SecurityStore(Path(temp))
            first_queue = SingleWriterQueue(store)
            second_queue = SingleWriterQueue(store)
            calls = []

            first = first_queue.run(
                WriteJob("job_1", "ledger", "same-key", "sha256:a"),
                lambda job: calls.append(job.job_id) or {"ok": True},
            )
            second = second_queue.run(
                WriteJob("job_2", "ledger", "same-key", "sha256:a"),
                lambda job: calls.append(job.job_id) or {"ok": True},
            )

            self.assertEqual(first.status, "committed")
            self.assertEqual(second.status, "committed")
            self.assertEqual(second.job_id, "job_1")
            self.assertEqual(calls, ["job_1"])

    def test_unknown_write_stops_retry(self):
        with TemporaryDirectory() as temp:
            queue = SingleWriterQueue(SecurityStore(Path(temp)))
            job = WriteJob("job_1", "ledger", "key_1", "sha256:a")

            def writer(_job):
                raise OSError("network lost after commit")

            result = queue.run(job, writer)
            self.assertEqual(result.status, "unknown")
            self.assertTrue(result.result["mayHaveWritten"])

    def test_stale_running_job_becomes_unknown_after_restart(self):
        with TemporaryDirectory() as temp:
            store = SecurityStore(Path(temp))
            stale = WriteJob(
                "job_1",
                "ledger",
                "same-key",
                "sha256:a",
                status="running",
                lease_owner="dead-worker",
                lease_expires_at=(
                    datetime.now(timezone.utc) - timedelta(minutes=5)
                ).isoformat(),
            )
            store.save("write_jobs", stale.job_id, stale.to_dict())
            queue = SingleWriterQueue(store)
            calls = []
            result = queue.run(
                WriteJob(
                    "job_2",
                    "ledger",
                    "same-key",
                    "sha256:a",
                ),
                lambda job: calls.append(job.job_id) or {"ok": True},
            )
            self.assertEqual(result.status, "unknown")
            self.assertTrue(result.result["mayHaveWritten"])
            self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
