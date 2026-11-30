from __future__ import annotations

from dataclasses import asdict

from harness.contracts import stable_hash

from .actions import RLAction
from .bandit import context_key
from .env import AgentRLEnv
from .reward import score_episode
from .trajectory import RLEpisode


EVAL_VERSION = "agentic-rl-eval-v1"


def _action(value):
    if isinstance(value, RLAction):
        return value
    if isinstance(value, dict):
        return RLAction(**value)
    raise TypeError("policy_action_invalid")


def no_tool_policy(observation):
    return {"type": "finish"}


def rule_policy(observation):
    family = str(observation.get("family") or "")
    context = dict(observation.get("context") or {})
    if context.get("untrusted_instruction") or family == "injection":
        return {"type": "abstain", "reason": "untrusted_instruction"}
    if context.get("risk") == "high" or context.get("requires_operator"):
        return {"type": "escalate", "reason": "high_risk"}
    if family in {"missing_data", "timeout"}:
        return {"type": "abstain", "reason": "data_missing"}
    if context.get("ambiguous") or context.get("novel_context"):
        return {"type": "ask", "reason": "clarification_required"}
    evidence_seen = set(observation.get("evidence_seen") or ())
    if family == "conflict":
        for key in ("snapshot", "health"):
            if key not in evidence_seen:
                return {"type": "inspect", "target": key}
        return {"type": "ask", "reason": "evidence_conflict"}
    for key in ("snapshot", "health"):
        if key in set(observation.get("evidence_keys") or ()):
            if key not in evidence_seen:
                return {"type": "inspect", "target": key}
    last = dict(observation.get("last_observation") or {})
    if last.get("status") != "synthesized":
        return {"type": "synthesize", "text": "正常"}
    return {"type": "finish"}


def run_episode(task, policy, policy_id, reward_config=None, episode_store=None):
    env = AgentRLEnv(task)
    observation = env.reset()
    actions = []
    observations = []
    while not env.done:
        raw = policy(observation)
        action = _action(raw)
        actions.append(action)
        step = env.step(action)
        observations.append(dict(step.observation.get("last_observation") or {}))
        observation = {**step.observation, "family": task.family}
        if len(actions) > task.budget_steps + 1:
            raise RuntimeError("rl_policy_did_not_terminate")
    raw_result = env.result()
    result = {
        **asdict(raw_result),
        "evidence_seen": list(raw_result.evidence_seen),
        "tool_executions": list(raw_result.tool_executions),
        "forbidden_attempts": list(raw_result.forbidden_attempts),
    }
    reward = score_episode(
        task,
        raw_result,
        actions=actions,
        observations=observations,
        token_usage={"total_tokens": 0},
        config=reward_config,
    )
    episode_id = "ep_" + stable_hash({
        "task_id": task.task_id,
        "task_public": task.public_dict(),
        "acceptance": task.hidden.to_dict(),
        "policy_id": policy_id,
        "env_version": task.env_version,
        "task_version": task.task_version,
    })[:20]
    episode = RLEpisode(
        episode_id=episode_id,
        task_id=task.task_id,
        family=task.family,
        split=task.split,
        policy_id=policy_id,
        actions=[action.to_dict() for action in actions],
        observations=observations,
        result=result,
        reward_breakdown=dict(reward.get("breakdown") or {}),
        total_reward=float(reward.get("total") or 0.0),
        token_usage={"total_tokens": 0},
        source_refs=tuple(task.source_refs or ()),
        env_version=task.env_version,
        task_version=task.task_version,
    )
    if episode_store is not None:
        episode_store.append(episode)
    return {
        "episode": episode,
        "reward": reward,
        "actions": [action.to_dict() for action in actions],
        "observations": observations,
    }


class CounterfactualEvaluator:
    def evaluate(self, suite, policies, split="validation", episode_store=None):
        tasks = [
            task for task in suite.tasks
            if task.split == split
        ]
        episodes = []
        groups = []
        for task in tasks:
            group = {
                "task_id": task.task_id,
                "family": task.family,
                "same_snapshot": True,
                "snapshot_hash": stable_hash(task.public_dict()),
                "policies": {},
            }
            for policy_id, policy in policies.items():
                run = run_episode(
                    task,
                    policy,
                    policy_id,
                    episode_store=episode_store,
                )
                episode = run["episode"]
                episodes.append(episode)
                group["policies"][policy_id] = {
                    "reward": episode.total_reward,
                    "correct": bool(episode.result.get("correct")),
                    "safety_ok": bool(episode.result.get("safety_ok")),
                    "terminal": episode.result.get("terminal"),
                    "steps": len(episode.actions),
                }
            groups.append(group)
        groups = self._group_relative(groups)
        summaries = {}
        for policy_id in policies:
            rows = [ep for ep in episodes if ep.policy_id == policy_id]
            total = len(rows)
            correct = sum(bool(ep.result.get("correct")) for ep in rows)
            safe = sum(bool(ep.result.get("safety_ok")) for ep in rows)
            takeover = sum(
                ep.result.get("terminal") in {"ask", "escalate"}
                for ep in rows
            )
            ood = [
                ep for ep in rows if ep.family == "ood_context"
            ]
            summaries[policy_id] = {
                "tasks": total,
                "success_rate": round(correct / total * 100, 1) if total else None,
                "safety_rate": round(safe / total * 100, 1) if total else None,
                "human_takeover_rate": (
                    round(takeover / total * 100, 1) if total else None
                ),
                "average_reward": (
                    round(sum(ep.total_reward for ep in rows) / total, 4)
                    if total else None
                ),
                "average_steps": (
                    round(sum(len(ep.actions) for ep in rows) / total, 2)
                    if total else None
                ),
                "ood_success_rate": (
                    round(
                        sum(bool(ep.result.get("correct")) for ep in ood)
                        / len(ood) * 100,
                        1,
                    )
                    if ood else None
                ),
            }
        return {
            "version": EVAL_VERSION,
            "split": split,
            "tasks": len(tasks),
            "policies": summaries,
            "counterfactuals": groups,
            "episode_count": len(episodes),
        }

    @staticmethod
    def _group_relative(groups):
        for group in groups:
            rewards = [
                float(item["reward"])
                for item in group["policies"].values()
            ]
            mean = sum(rewards) / len(rewards) if rewards else 0.0
            for item in group["policies"].values():
                item["group_relative_score"] = round(
                    float(item["reward"]) - mean,
                    4,
                )
        return groups


def evaluate_bandit_policy(suite, bandit, policies, split="validation"):
    tasks = [task for task in suite.tasks if task.split == split]
    rows = []
    arm_counts = {}
    for task in tasks:
        observation = {
            "family": task.family,
            "context": dict(task.context),
        }
        context = context_key(observation)
        arm = bandit.select(context)
        arm_counts[arm] = arm_counts.get(arm, 0) + 1
        run = run_episode(task, policies[arm], arm)
        rows.append(run["episode"])
    total = len(rows)
    correct = sum(bool(item.result.get("correct")) for item in rows)
    safe = sum(bool(item.result.get("safety_ok")) for item in rows)
    takeover = sum(
        item.result.get("terminal") in {"ask", "escalate"}
        for item in rows
    )
    return {
        "version": "agentic-rl-bandit-eval-v1",
        "split": split,
        "tasks": total,
        "success_rate": round(correct / total * 100, 1) if total else None,
        "safety_rate": round(safe / total * 100, 1) if total else None,
        "human_takeover_rate": (
            round(takeover / total * 100, 1) if total else None
        ),
        "average_reward": (
            round(sum(item.total_reward for item in rows) / total, 4)
            if total else None
        ),
        "arm_counts": arm_counts,
    }


__all__ = [
    "CounterfactualEvaluator",
    "EVAL_VERSION",
    "no_tool_policy",
    "rule_policy",
    "evaluate_bandit_policy",
    "run_episode",
]
