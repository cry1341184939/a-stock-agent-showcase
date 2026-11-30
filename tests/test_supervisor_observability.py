from __future__ import annotations

import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = ROOT / "agent-workspace"
if str(WORKSPACE) not in sys.path:
    sys.path.insert(0, str(WORKSPACE))

from harness.supervisor.observability.contracts import (
    ModelUsage,
    ObservationEvent,
    TaskEvaluation,
)
from harness.supervisor.observability.metrics import (
    aggregate_observability,
)
from harness.supervisor.observability.replay import replay_run
from harness.supervisor.observability.store import ObservabilityStore


class ObservabilityStoreTests(unittest.TestCase):
    def test_store_is_independent_idempotent_redacted_and_append_only(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / "nested" / "observability.db"
            store = ObservabilityStore(path)
            event = ObservationEvent(
                event_id="evt_1",
                run_id="run_1",
                trace_id="trace_1",
                span_id="span_1",
                kind="tool",
                status="succeeded",
                payload={"api_key": "sk-secret", "safe": "保留"},
            )
            store.append(event)
            store.append(event)
            self.assertEqual(len(store.events("run_1")), 1)
            self.assertEqual(
                store.events("run_1")[0]["payload"]["api_key"],
                "***",
            )
            self.assertEqual(path.name, "observability.db")
            evidence = store.append_only_evidence()
            self.assertEqual(evidence["integrity"], "ok")
            self.assertIn("append_only", evidence["trigger"])

    def test_events_have_monotonic_sequence_and_hash_chain(self):
        with TemporaryDirectory() as temp:
            store = ObservabilityStore(Path(temp) / "observability.db")
            for index in range(2):
                store.append(ObservationEvent(
                    event_id=f"evt_{index}",
                    run_id="run_1",
                    trace_id="trace_1",
                    span_id=f"span_{index}",
                    kind="planner",
                    status="succeeded",
                ))
            rows = store.events("run_1")
            self.assertEqual([row["sequence"] for row in rows], [1, 2])
            self.assertTrue(all(row["event_hash"] for row in rows))
            self.assertEqual(replay_run(rows)["status"], "match")

    def test_broken_chain_is_incomplete_not_silently_replayed(self):
        events = [
            ObservationEvent(
                event_id="evt_1",
                run_id="run_1",
                trace_id="trace_1",
                span_id="span_1",
                kind="tool",
                status="succeeded",
            ).to_dict(),
            ObservationEvent(
                event_id="evt_2",
                run_id="run_1",
                trace_id="trace_1",
                span_id="span_2",
                kind="tool",
                status="succeeded",
            ).to_dict(),
        ]
        for event in events:
            event["sequence"] = 2
        self.assertEqual(replay_run(events)["status"], "incomplete")


class ObservabilityMetricTests(unittest.TestCase):
    def test_four_dimensions_and_provider_usage_have_explicit_denominators(self):
        usage = ModelUsage(
            provider="deepseek",
            model="deepseek-flash",
            prompt_tokens=100,
            completion_tokens=20,
            total_tokens=120,
            cost_amount=0.12,
            cost_currency="USD",
            cost_source="provider",
        )
        events = [
            ObservationEvent(
                event_id="evt_success",
                run_id="run_success",
                trace_id="trace_success",
                span_id="span_success",
                kind="run",
                status="succeeded",
            ),
            ObservationEvent(
                event_id="evt_pause",
                run_id="run_pause",
                trace_id="trace_pause",
                span_id="span_pause",
                kind="run",
                status="waiting_confirmation",
            ),
            ObservationEvent(
                event_id="evt_approval",
                run_id="run_pause",
                trace_id="trace_pause",
                span_id="span_approval",
                kind="approval",
                status="confirmed",
                actor="user",
            ),
            ObservationEvent(
                event_id="evt_usage",
                run_id="run_success",
                trace_id="trace_success",
                span_id="span_usage",
                kind="planner",
                status="succeeded",
                usage=usage,
            ),
        ]
        metrics = aggregate_observability(
            events,
            evaluations=[
                TaskEvaluation(
                    evaluation_id="eval_1",
                    run_id="run_success",
                    label="expected_action",
                    actor="reviewer",
                    reason="人工确认动作正确",
                ),
            ],
        )
        self.assertEqual(metrics["task_success"]["rate"], 100.0)
        self.assertEqual(metrics["task_success"]["terminal"], 1)
        self.assertEqual(metrics["task_success"]["open"], 1)
        self.assertEqual(metrics["human_takeover"]["rate"], 50.0)
        self.assertEqual(metrics["cost"]["provider_calls"], 1)
        self.assertEqual(metrics["cost"]["prompt_tokens"], 100)
        self.assertEqual(metrics["cost"]["completion_tokens"], 20)
        self.assertEqual(metrics["cost"]["estimated_amount"], 0.12)
        self.assertEqual(metrics["cost"]["amount_source"], "provider")
        self.assertEqual(metrics["misoperation"]["labeled"], 1)
        self.assertEqual(metrics["misoperation"]["rate"], 0.0)

    def test_missing_samples_are_null_and_unknown_writes_are_not_fake_success(self):
        metrics = aggregate_observability([])
        self.assertIsNone(metrics["task_success"]["rate"])
        self.assertIsNone(metrics["human_takeover"]["rate"])
        self.assertIsNone(metrics["misoperation"]["rate"])
        self.assertIsNone(metrics["cost"]["estimated_amount"])

        unknown = ObservationEvent(
            event_id="evt_unknown",
            run_id="run_unknown",
            trace_id="trace_unknown",
            span_id="span_unknown",
            kind="tool",
            status="unknown",
            error_code="write_outcome_unknown",
        )
        metrics = aggregate_observability([unknown])
        self.assertEqual(metrics["misoperation"]["unresolved"], 1)
        self.assertIsNone(metrics["misoperation"]["rate"])


if __name__ == "__main__":
    unittest.main()
