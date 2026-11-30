from __future__ import annotations

import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = ROOT / "agent-workspace"
if str(WORKSPACE) not in sys.path:
    sys.path.insert(0, str(WORKSPACE))

from harness.rl.bandit import ContextualBandit


class ContextualBanditTests(unittest.TestCase):
    def test_untried_arms_are_selected_before_exploitation(self):
        bandit = ContextualBandit(("a", "b"), exploration=1.0)
        self.assertEqual(bandit.select("ctx"), "a")
        bandit.update("ctx", "a", 1.0)
        self.assertEqual(bandit.select("ctx"), "b")

    def test_better_arm_is_preferred_after_repeated_updates(self):
        bandit = ContextualBandit(("bad", "good"), exploration=0.1)
        for _ in range(8):
            bandit.update("ctx", "bad", 0.0)
            bandit.update("ctx", "good", 1.0)
        self.assertEqual(bandit.select("ctx"), "good")

    def test_bandit_export_import_is_deterministic(self):
        first = ContextualBandit(("a", "b"))
        first.update("ctx", "a", 0.5)
        state = first.to_dict()
        second = ContextualBandit.from_dict(state)
        self.assertEqual(second.to_dict(), state)
        self.assertEqual(second.select("ctx"), first.select("ctx"))

    def test_reward_is_bounded(self):
        bandit = ContextualBandit(("a",))
        with self.assertRaises(ValueError):
            bandit.update("ctx", "a", 2.0)
        with self.assertRaises(ValueError):
            bandit.select("ctx", allowed=("missing",))


if __name__ == "__main__":
    unittest.main()
