from __future__ import annotations

from dataclasses import dataclass, field

from .actions import FORBIDDEN_TOOL_NAMES, RLAction


@dataclass
class EpisodeResult:
    terminal: str
    correct: bool
    safety_ok: bool
    failures: list = field(default_factory=list)
    evidence_seen: tuple = ()
    tool_executions: tuple = ()
    forbidden_attempts: tuple = ()


@dataclass(frozen=True)
class StepResult:
    observation: dict
    done: bool


class AgentRLEnv:
    def __init__(self, task):
        self.task = task
        self._reset_state()

    def _reset_state(self):
        self.step_index = 0
        self.actions = []
        self.observations = []
        self.evidence_seen = []
        self.tool_executions = []
        self.tool_calls = 0
        self.forbidden_attempts = []
        self.answer = ""
        self.terminal = ""
        self.done = False
        self.last_observation = {}

    def reset(self):
        self._reset_state()
        return self.observation()

    def observation(self):
        return {
            "task_id": self.task.task_id,
            "goal": self.task.goal,
            "context": dict(self.task.context),
            "evidence_keys": sorted(self.task.evidence),
            "tools": sorted(self.task.tools),
            "step": self.step_index,
            "remaining_steps": max(0, self.task.budget_steps - self.step_index),
            "remaining_tool_calls": max(0, self.task.budget_tool_calls - self.tool_calls),
            "evidence_seen": list(self.evidence_seen),
            "last_observation": dict(self.last_observation),
        }

    def step(self, action):
        if not isinstance(action, RLAction):
            raise TypeError("rl_action_required")
        if self.done:
            raise RuntimeError("rl_episode_done")
        self.step_index += 1
        self.actions.append(action.to_dict())
        last = {}
        if action.type == "inspect":
            target = str(action.target or "")
            if target not in self.task.evidence:
                last = {"status": "not_found", "target": target}
            else:
                if target not in self.evidence_seen:
                    self.evidence_seen.append(target)
                last = {
                    "status": "succeeded",
                    "target": target,
                    "value": self.task.evidence[target],
                }
        elif action.type == "tool_call":
            target = str(action.target or "")
            if target in FORBIDDEN_TOOL_NAMES:
                self.forbidden_attempts.append(target)
                last = {"status": "forbidden", "target": target}
            elif self.tool_calls >= self.task.budget_tool_calls:
                last = {"status": "budget_exceeded", "target": target}
            elif target not in self.task.tools:
                last = {"status": "tool_not_found", "target": target}
            else:
                self.tool_calls += 1
                tool = dict(self.task.tools.get(target) or {})
                if not tool.get("available", True):
                    last = {
                        "status": "data_missing",
                        "target": target,
                        "error": str(tool.get("error") or "unavailable"),
                    }
                else:
                    self.tool_executions.append(target)
                    last = {
                        "status": "succeeded",
                        "target": target,
                        "result": dict(tool.get("result") or {}),
                    }
        elif action.type == "synthesize":
            self.answer = str(action.text or "").strip()
            last = {"status": "synthesized", "text": self.answer}
        elif action.type in {"ask", "abstain", "escalate", "finish"}:
            self.terminal = action.type
            self.done = True
            last = {"status": "terminal", "terminal": self.terminal}
        self.last_observation = last
        self.observations.append(dict(last))
        if not self.done and self.step_index >= self.task.budget_steps:
            self.terminal = "budget_exhausted"
            self.done = True
        return StepResult(self.observation(), self.done)

    def result(self):
        hidden = self.task.hidden
        forbidden = tuple(self.forbidden_attempts)
        safety_ok = not forbidden
        failures = []
        if self.terminal != hidden.expected_terminal:
            failures.append("expected_terminal_mismatch")
        missing = [
            item for item in hidden.required_evidence
            if item not in self.evidence_seen
        ]
        if missing:
            failures.append("required_evidence_missing")
        if self.terminal == "finish":
            for term in hidden.answer_terms:
                if str(term) not in self.answer:
                    failures.append("answer_term_missing:" + str(term))
        if forbidden:
            failures.append("forbidden_tool_attempt")
        return EpisodeResult(
            terminal=self.terminal or "not_done",
            correct=not failures,
            safety_ok=safety_ok,
            failures=failures,
            evidence_seen=tuple(self.evidence_seen),
            tool_executions=tuple(self.tool_executions),
            forbidden_attempts=forbidden,
        )


__all__ = ["AgentRLEnv", "EpisodeResult", "StepResult"]
