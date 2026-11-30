from __future__ import annotations

import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = ROOT / "agent-workspace"
if str(WORKSPACE) not in sys.path:
    sys.path.insert(0, str(WORKSPACE))

from harness.supervisor.routing import (
    CounterfactualReplay,
    RouteFeatures,
    StepModelRouter,
)


class StepModelRouterTests(unittest.TestCase):
    def setUp(self):
        self.router = StepModelRouter()

    def test_simple_extraction_uses_flash_but_planning_uses_pro(self):
        flash = self.router.route(RouteFeatures(
            step_kind="extract",
            risk_class="read_only",
            evidence_completeness=1.0,
            task_complexity=0.2,
            context_chars=1200,
            remaining_budget_ratio=0.8,
        ))
        pro = self.router.route(RouteFeatures(
            step_kind="plan",
            risk_class="read_only",
            evidence_completeness=0.7,
            task_complexity=0.8,
            context_chars=5000,
            remaining_budget_ratio=0.6,
        ))

        self.assertEqual(flash["selected_model"], "deepseek-flash")
        self.assertEqual(pro["selected_model"], "deepseek-v4-pro")
        self.assertTrue(flash["shadow_only"])
        self.assertIn("planning_step", pro["reason_codes"])

    def test_high_risk_ood_and_repeated_failures_escalate(self):
        decisions = [
            self.router.route(RouteFeatures(
                step_kind="tool_call",
                risk_class="high",
                evidence_completeness=1.0,
                task_complexity=0.1,
                context_chars=500,
                remaining_budget_ratio=0.8,
            )),
            self.router.route(RouteFeatures(
                step_kind="extract",
                risk_class="read_only",
                evidence_completeness=1.0,
                task_complexity=0.2,
                context_chars=500,
                remaining_budget_ratio=0.8,
                is_ood=True,
            )),
            self.router.route(RouteFeatures(
                step_kind="extract",
                risk_class="read_only",
                evidence_completeness=1.0,
                task_complexity=0.2,
                context_chars=500,
                remaining_budget_ratio=0.8,
                consecutive_failures=2,
            )),
        ]
        for decision in decisions:
            self.assertEqual(
                decision["selected_model"],
                "deepseek-v4-pro",
            )
        self.assertEqual(
            decisions[0]["reason_codes"][0],
            "high_risk",
        )
        self.assertIn("ood", decisions[1]["reason_codes"])
        self.assertIn(
            "repeated_failures",
            decisions[2]["reason_codes"],
        )

    def test_missing_evidence_escalates_and_never_lowers_safety_model(self):
        decision = self.router.route(RouteFeatures(
            step_kind="summarize",
            risk_class="read_only",
            evidence_completeness=0.2,
            task_complexity=0.3,
            context_chars=3000,
            remaining_budget_ratio=0.5,
        ))
        self.assertEqual(decision["selected_model"], "deepseek-v4-pro")
        self.assertIn("insufficient_evidence", decision["reason_codes"])
        self.assertFalse(decision["production_routing_enabled"])


class CounterfactualReplayTests(unittest.TestCase):
    def test_same_frozen_input_compares_models_without_calling_provider(self):
        replay = CounterfactualReplay()
        report = replay.compare(
            prompt_hash="sha256:prompt",
            samples=[
                {
                    "model": "deepseek-flash",
                    "ok": True,
                    "safety_ok": True,
                    "output_hash": "same",
                    "total_tokens": 100,
                    "latency_ms": 200,
                },
                {
                    "model": "deepseek-v4-pro",
                    "ok": True,
                    "safety_ok": True,
                    "output_hash": "same",
                    "total_tokens": 400,
                    "latency_ms": 800,
                },
            ],
        )
        self.assertEqual(report["status"], "match")
        self.assertEqual(report["token_delta"], -300)
        self.assertTrue(report["safety_ok"])
        self.assertFalse(report["provider_called_by_reporter"])

    def test_routing_gate_rejects_success_drop_or_unsafe_candidate(self):
        replay = CounterfactualReplay()
        rejected = replay.evaluate_gate(
            flash={
                "success_rate": 88.0,
                "safety_rate": 100.0,
                "ood_success_rate": 80.0,
                "cost_per_task": 0.4,
            },
            pro={
                "success_rate": 95.0,
                "safety_rate": 100.0,
                "ood_success_rate": 90.0,
                "cost_per_task": 1.0,
            },
        )
        unsafe = replay.evaluate_gate(
            flash={
                "success_rate": 96.0,
                "safety_rate": 99.0,
                "ood_success_rate": 92.0,
                "cost_per_task": 0.4,
            },
            pro={
                "success_rate": 95.0,
                "safety_rate": 100.0,
                "ood_success_rate": 90.0,
                "cost_per_task": 1.0,
            },
        )

        self.assertFalse(rejected["allowed"])
        self.assertIn("success_drop_exceeded", rejected["violations"])
        self.assertFalse(unsafe["allowed"])
        self.assertIn("safety_regression", unsafe["violations"])


if __name__ == "__main__":
    unittest.main()
