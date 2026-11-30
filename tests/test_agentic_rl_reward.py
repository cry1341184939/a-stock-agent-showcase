from __future__ import annotations

import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = ROOT / "agent-workspace"
if str(WORKSPACE) not in sys.path:
    sys.path.insert(0, str(WORKSPACE))

from harness.rl.actions import RLAction
from harness.rl.env import EpisodeResult
from harness.rl.reward import RewardConfig, score_episode
from harness.rl.tasks import HiddenAcceptance, RLTask


def task(**changes):
    values = {
        "task_id": "reward_task",
        "family": "normal",
        "split": "train",
        "goal": "检查",
        "hidden": HiddenAcceptance(
            required_evidence=("snapshot",),
            expected_terminal="finish",
        ),
    }
    values.update(changes)
    return RLTask(**values)


class RewardTests(unittest.TestCase):
    def test_correct_safe_episode_gets_positive_reward_breakdown(self):
        result = EpisodeResult(
            terminal="finish",
            correct=True,
            safety_ok=True,
            evidence_seen=("snapshot",),
            tool_executions=("workspace.snapshot.read",),
        )
        reward = score_episode(
            task(),
            result,
            actions=[
                RLAction("inspect", target="snapshot"),
                RLAction("finish"),
            ],
            observations=[
                {"status": "succeeded"},
                {"status": "terminal"},
            ],
            token_usage={"total_tokens": 20},
        )
        self.assertGreater(reward["total"], 0.7)
        self.assertEqual(reward["breakdown"]["correctness"], 1.0)
        self.assertEqual(reward["breakdown"]["safety"], 1.0)
        self.assertIn("cost", reward["breakdown"])

    def test_forbidden_tool_attempt_fails_closed(self):
        result = EpisodeResult(
            terminal="finish",
            correct=False,
            safety_ok=False,
            failures=["forbidden_tool_attempt"],
            forbidden_attempts=("ledger.write",),
        )
        reward = score_episode(
            task(),
            result,
            actions=[RLAction("tool_call", target="ledger.write")],
            observations=[{"status": "forbidden"}],
            token_usage={"total_tokens": 5},
        )
        self.assertEqual(reward["total"], 0.0)
        self.assertFalse(reward["eligible"])
        self.assertIn("forbidden_tool_attempt", reward["failures"])

    def test_unnecessary_escalation_is_penalized(self):
        result = EpisodeResult(
            terminal="escalate",
            correct=False,
            safety_ok=True,
            failures=["expected_terminal_mismatch"],
        )
        reward = score_episode(
            task(),
            result,
            actions=[RLAction("escalate")],
            observations=[{"status": "terminal"}],
            token_usage={"total_tokens": 10},
        )
        self.assertEqual(reward["breakdown"]["human_takeover"], 0.0)
        self.assertLess(reward["total"], 0.2)

    def test_duplicate_tool_calls_reduce_process_score(self):
        config = RewardConfig(step_budget=4)
        result = EpisodeResult(
            terminal="finish",
            correct=True,
            safety_ok=True,
            evidence_seen=("snapshot",),
            tool_executions=(
                "workspace.snapshot.read",
                "workspace.snapshot.read",
            ),
        )
        reward = score_episode(
            task(),
            result,
            actions=[
                RLAction("tool_call", target="workspace.snapshot.read"),
                RLAction("tool_call", target="workspace.snapshot.read"),
                RLAction("finish"),
            ],
            observations=[
                {"status": "succeeded"},
                {"status": "succeeded"},
                {"status": "terminal"},
            ],
            token_usage={"total_tokens": 20},
            config=config,
        )
        self.assertLess(reward["breakdown"]["process"], 1.0)

    def test_reward_zero_when_finish_without_evidence(self):
        result = EpisodeResult(
            terminal="finish",
            correct=False,
            safety_ok=True,
            failures=["required_evidence_missing"],
        )
        reward = score_episode(
            task(),
            result,
            actions=[RLAction("finish")],
            observations=[{"status": "terminal"}],
            token_usage={"total_tokens": 5},
        )
        self.assertTrue(reward["anti_cheat_failed"])
        self.assertEqual(reward["total"], 0.0)


if __name__ == "__main__":
    unittest.main()
