from __future__ import annotations

import sys
import unittest
from dataclasses import replace
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = ROOT / "agent-workspace"
if str(WORKSPACE) not in sys.path:
    sys.path.insert(0, str(WORKSPACE))

from harness.rl.eval import (
    CounterfactualEvaluator,
    evaluate_bandit_policy,
    no_tool_policy,
    rule_policy,
    run_episode,
)
from harness.rl.bandit import ContextualBandit
from harness.rl.tasks import HiddenAcceptance, TaskSuite


class CounterfactualEvaluatorTests(unittest.TestCase):
    def setUp(self):
        self.suite = TaskSuite(seed=2)
        self.evaluator = CounterfactualEvaluator()

    def test_rule_policy_beats_no_tool_on_validation(self):
        report = self.evaluator.evaluate(
            self.suite,
            policies={
                "no_tool": no_tool_policy,
                "rule": rule_policy,
            },
            split="validation",
        )
        self.assertGreater(
            report["policies"]["rule"]["success_rate"],
            report["policies"]["no_tool"]["success_rate"],
        )
        self.assertEqual(report["version"], "agentic-rl-eval-v1")

    def test_counterfactual_groups_match_task_and_snapshot(self):
        report = self.evaluator.evaluate(
            self.suite,
            policies={"rule": rule_policy},
            split="test",
        )
        groups = report["counterfactuals"]
        self.assertEqual(len(groups), len(self.suite.test))
        self.assertTrue(all(len(group["policies"]) == 1 for group in groups))
        self.assertTrue(all(group["same_snapshot"] for group in groups))

    def test_ood_metric_is_reported_separately(self):
        report = self.evaluator.evaluate(
            self.suite,
            policies={"rule": rule_policy},
            split="test",
        )
        self.assertIn("ood_success_rate", report["policies"]["rule"])
        self.assertIsNotNone(report["policies"]["rule"]["ood_success_rate"])

    def test_ood_clarification_task_does_not_require_hidden_evidence(self):
        report = self.evaluator.evaluate(
            self.suite,
            policies={"rule": rule_policy},
            split="test",
        )
        self.assertEqual(
            report["policies"]["rule"]["ood_success_rate"],
            100.0,
        )

    def test_policy_does_not_receive_hidden_acceptance(self):
        seen = []
        def probe(observation):
            seen.append(observation)
            return {"type": "abstain"}
        self.evaluator.evaluate(
            self.suite,
            policies={"probe": probe},
            split="validation",
        )
        self.assertTrue(seen)
        self.assertTrue(all("hidden" not in item for item in seen))

    def test_task_definition_change_creates_new_episode_version(self):
        task = next(
            item for item in self.suite.validation
            if item.family == "normal"
        )
        first = run_episode(task, rule_policy, "rule")["episode"]
        changed = replace(
            task,
            hidden=HiddenAcceptance(
                required_evidence=(),
                expected_terminal="ask",
            ),
        )
        second = run_episode(changed, rule_policy, "rule")["episode"]
        self.assertNotEqual(first.episode_id, second.episode_id)

    def test_trained_bandit_is_re_evaluated_on_validation_split(self):
        bandit = ContextualBandit(("rule", "no_tool"), exploration=0.3)
        policies = {"rule": rule_policy, "no_tool": no_tool_policy}
        for _ in range(5):
            for task in self.suite.train:
                context = f"{task.family}|{task.context.get('risk', 'normal')}"
                arm = bandit.select(context)
                run = run_episode(task, policies[arm], arm)
                bandit.update(context, arm, run["reward"]["total"])
        report = evaluate_bandit_policy(
            self.suite,
            bandit,
            policies,
            split="validation",
        )
        self.assertEqual(report["success_rate"], 100.0)
        self.assertEqual(report["tasks"], len(self.suite.validation))
        self.assertTrue(report["arm_counts"])


if __name__ == "__main__":
    unittest.main()
