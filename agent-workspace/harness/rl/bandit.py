from __future__ import annotations

import math


def context_key(observation):
    observation = dict(observation or {})
    family = str(observation.get("family") or "unknown")
    risk = str(
        (observation.get("context") or {}).get("risk")
        or "normal"
    )
    return family + "|" + risk


class ContextualBandit:
    def __init__(self, arms, exploration=0.7):
        self.arms = tuple(dict.fromkeys(str(item) for item in arms))
        if not self.arms:
            raise ValueError("bandit_arms_required")
        self.exploration = max(0.0, float(exploration))
        self.state = {}

    def _context(self, context):
        key = str(context or "default")
        self.state.setdefault(
            key,
            {
                "counts": {arm: 0 for arm in self.arms},
                "values": {arm: 0.0 for arm in self.arms},
            },
        )
        return self.state[key]

    def select(self, context, allowed=None):
        allowed = tuple(allowed or self.arms)
        if not allowed or any(arm not in self.arms for arm in allowed):
            raise ValueError("bandit_arm_unknown")
        row = self._context(context)
        untried = [
            arm for arm in allowed
            if int(row["counts"].get(arm, 0)) == 0
        ]
        if untried:
            return untried[0]
        total = sum(int(row["counts"].get(arm, 0)) for arm in allowed)
        best = None
        best_score = None
        for arm in allowed:
            count = max(1, int(row["counts"].get(arm, 0)))
            mean = float(row["values"].get(arm, 0.0)) / count
            bonus = self.exploration * math.sqrt(
                math.log(max(1, total) + 1) / count
            )
            score = mean + bonus
            if best_score is None or score > best_score:
                best, best_score = arm, score
        return best

    def update(self, context, arm, reward):
        arm = str(arm)
        if arm not in self.arms:
            raise ValueError("bandit_arm_unknown")
        reward = float(reward)
        if reward < 0.0 or reward > 1.0:
            raise ValueError("bandit_reward_invalid")
        row = self._context(context)
        row["counts"][arm] = int(row["counts"].get(arm, 0)) + 1
        row["values"][arm] = round(
            float(row["values"].get(arm, 0.0)) + reward,
            6,
        )
        return row

    def to_dict(self):
        return {
            "version": "contextual-bandit-v1",
            "arms": list(self.arms),
            "exploration": self.exploration,
            "state": self.state,
        }

    @classmethod
    def from_dict(cls, value):
        payload = dict(value or {})
        bandit = cls(
            payload.get("arms") or (),
            exploration=payload.get("exploration", 0.7),
        )
        bandit.state = {
            str(context): {
                "counts": {
                    arm: int(counts.get(arm, 0))
                    for arm in bandit.arms
                },
                "values": {
                    arm: float(values.get(arm, 0.0))
                    for arm in bandit.arms
                },
            }
            for context, row in (payload.get("state") or {}).items()
            for counts, values in [(
                dict(row.get("counts") or {}),
                dict(row.get("values") or {}),
            )]
        }
        return bandit


__all__ = ["ContextualBandit", "context_key"]
