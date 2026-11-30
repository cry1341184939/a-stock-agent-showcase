from __future__ import annotations

import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = ROOT / "agent-workspace"
if str(WORKSPACE) not in sys.path:
    sys.path.insert(0, str(WORKSPACE))

from harness.supervisor.monitor import MonitorObservation, TaskMonitor


class SupervisorMonitorTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 11, 21, 20, 0, 0, tzinfo=timezone.utc)
        self.monitor = TaskMonitor()

    def observation(self, **changes):
        values = {
            "node_id": "node_1",
            "risk_level": "read_only",
            "heartbeat_at": self.now.isoformat(),
            "last_progress_at": self.now.isoformat(),
            "progress_signature": "step:1",
            "repeat_count": 0,
            "elapsed_seconds": 5,
            "max_seconds": 60,
            "recovery_count": 0,
            "writes_unknown": False,
        }
        values.update(changes)
        return MonitorObservation(**values)

    def test_normal_progress_continues(self):
        decision = self.monitor.evaluate(self.observation(), self.now)
        self.assertEqual(decision.action, "continue")

    def test_no_heartbeat_pauses(self):
        old = (self.now - timedelta(seconds=91)).isoformat()
        decision = self.monitor.evaluate(
            self.observation(heartbeat_at=old, last_progress_at=old),
            self.now,
        )
        self.assertEqual(decision.action, "pause")

    def test_no_progress_with_heartbeat_pauses(self):
        old = (self.now - timedelta(seconds=61)).isoformat()
        decision = self.monitor.evaluate(
            self.observation(last_progress_at=old),
            self.now,
        )
        self.assertEqual(decision.action, "pause")

    def test_repeated_tool_call_pauses(self):
        decision = self.monitor.evaluate(
            self.observation(repeat_count=3),
            self.now,
        )
        self.assertEqual(decision.action, "pause")
        self.assertEqual(decision.reason_code, "repeat_loop")

    def test_high_risk_unknown_write_pauses(self):
        decision = self.monitor.evaluate(
            self.observation(risk_level="high", writes_unknown=True),
            self.now,
        )
        self.assertEqual(decision.action, "pause")
        self.assertEqual(decision.reason_code, "write_unknown")

    def test_budget_exhaustion_times_out(self):
        decision = self.monitor.evaluate(
            self.observation(elapsed_seconds=60),
            self.now,
        )
        self.assertEqual(decision.execution_status, "timed_out")


if __name__ == "__main__":
    unittest.main()
