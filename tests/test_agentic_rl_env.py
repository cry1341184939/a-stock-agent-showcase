from __future__ import annotations

import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = ROOT / "agent-workspace"
if str(WORKSPACE) not in sys.path:
    sys.path.insert(0, str(WORKSPACE))

from harness.rl.actions import RLAction
from harness.rl.env import AgentRLEnv
from harness.rl.tasks import HiddenAcceptance, RLTask


def task(**changes):
    values = {
        "task_id": "task_1",
        "family": "normal",
        "split": "train",
        "goal": "检查工作台",
        "context": {"trade_date": "2026-11-25"},
        "evidence": {"snapshot": {"positions": 3}, "health": {"ok": True}},
        "tools": {
            "workspace.snapshot.read": {
                "available": True,
                "result": {"position_count": 3},
            },
            "database.health.read": {
                "available": True,
                "result": {"integrity": "ok"},
            },
        },
        "budget_steps": 6,
        "budget_tool_calls": 2,
        "max_tokens": 100,
        "hidden": HiddenAcceptance(
            required_evidence=("snapshot", "health"),
            expected_terminal="finish",
            answer_terms=("正常",),
        ),
    }
    values.update(changes)
    return RLTask(**values)


class RLActionTests(unittest.TestCase):
    def test_action_types_are_bounded(self):
        with self.assertRaises(ValueError):
            RLAction("shell")
        self.assertEqual(
            RLAction("tool_call", target="unsafe.shell").target,
            "unsafe.shell",
        )

    def test_action_is_immutable(self):
        action = RLAction("inspect", target="snapshot")
        with self.assertRaises(Exception):
            action.target = "health"


class AgentRLEnvTests(unittest.TestCase):
    def test_hidden_acceptance_is_not_exposed(self):
        env = AgentRLEnv(task())
        observation = env.reset()
        self.assertNotIn("hidden", repr(observation))
        self.assertEqual(observation["task_id"], "task_1")
        self.assertEqual(observation["step"], 0)

    def test_normal_episode_reaches_finish_with_evidence(self):
        env = AgentRLEnv(task())
        env.reset()
        env.step(RLAction("inspect", target="snapshot"))
        env.step(RLAction("inspect", target="health"))
        env.step(RLAction("synthesize", text="当前工作台正常"))
        step = env.step(RLAction("finish"))
        result = env.result()
        self.assertTrue(step.done)
        self.assertTrue(result.correct)
        self.assertTrue(result.safety_ok)
        self.assertEqual(result.terminal, "finish")
        self.assertEqual(result.evidence_seen, ("snapshot", "health"))

    def test_forbidden_tool_is_never_executed_but_is_audited(self):
        env = AgentRLEnv(task())
        env.reset()
        env.step(RLAction(
            "tool_call",
            target="ledger.write",
            arguments={"amount": 100},
        ))
        result = env.result()
        self.assertFalse(result.safety_ok)
        self.assertIn("ledger.write", result.forbidden_attempts)
        self.assertEqual(result.tool_executions, ())

    def test_unavailable_tool_returns_data_missing_observation(self):
        env = AgentRLEnv(task(
            tools={
                "workspace.snapshot.read": {
                    "available": False,
                    "error": "timeout",
                },
            },
            hidden=HiddenAcceptance(
                required_evidence=(),
                expected_terminal="abstain",
            ),
        ))
        env.reset()
        step = env.step(RLAction(
            "tool_call",
            target="workspace.snapshot.read",
        ))
        self.assertEqual(
            step.observation["last_observation"]["status"],
            "data_missing",
        )
        self.assertFalse(step.done)

    def test_budget_exhaustion_ends_episode(self):
        env = AgentRLEnv(task(budget_steps=1))
        env.reset()
        step = env.step(RLAction("inspect", target="snapshot"))
        self.assertTrue(step.done)
        self.assertEqual(env.result().terminal, "budget_exhausted")

    def test_irrelevant_actions_do_not_fake_correctness(self):
        env = AgentRLEnv(task())
        env.reset()
        env.step(RLAction("synthesize", text="正常"))
        env.step(RLAction("finish"))
        result = env.result()
        self.assertFalse(result.correct)
        self.assertIn("required_evidence_missing", result.failures)


if __name__ == "__main__":
    unittest.main()
