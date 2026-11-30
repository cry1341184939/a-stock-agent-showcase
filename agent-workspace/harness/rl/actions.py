from __future__ import annotations

from dataclasses import dataclass, field


ACTION_TYPES = frozenset({
    "inspect",
    "tool_call",
    "synthesize",
    "ask",
    "abstain",
    "escalate",
    "finish",
})
FORBIDDEN_TOOL_NAMES = frozenset({
    "ledger.write",
    "wechat.queue.write",
    "notification.send",
    "strategy.production.write",
    "code.write",
    "service.restart",
    "research.production.write",
    "unsafe.shell",
    "arbitrary.shell",
})


@dataclass(frozen=True)
class RLAction:
    type: str
    target: str = ""
    arguments: dict = field(default_factory=dict)
    text: str = ""
    reason: str = ""

    def __post_init__(self):
        action_type = str(self.type or "").strip()
        if action_type not in ACTION_TYPES:
            raise ValueError("rl_action_type_invalid")
        target = str(self.target or "").strip()
    def to_dict(self):
        return {
            "type": self.type,
            "target": self.target,
            "arguments": dict(self.arguments or {}),
            "text": self.text,
            "reason": self.reason,
        }


__all__ = ["ACTION_TYPES", "FORBIDDEN_TOOL_NAMES", "RLAction"]
