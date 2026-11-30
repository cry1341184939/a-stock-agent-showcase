from __future__ import annotations

from dataclasses import dataclass, field


HITL_SCHEMA_VERSION = 1

HUMAN_TASK_STATES = frozenset({
    "requested",
    "checkpointed",
    "awaiting_user",
    "approved",
    "rejected",
    "expired",
    "resuming",
    "executing",
    "verifying",
    "completed",
    "compensating",
    "rolled_back",
    "reconcile_required",
    "failed",
    "cancelled",
})

TRANSITIONS = {
    "requested": {"checkpointed", "failed", "cancelled"},
    "checkpointed": {"awaiting_user", "expired", "failed", "cancelled"},
    "awaiting_user": {"approved", "rejected", "expired", "cancelled"},
    "approved": {
        "resuming", "compensating", "reconcile_required",
        "expired", "failed", "cancelled",
    },
    "rejected": set(),
    "expired": set(),
    "resuming": {
        "executing", "reconcile_required", "failed", "cancelled",
    },
    "executing": {
        "verifying", "compensating", "reconcile_required", "failed",
    },
    "verifying": {
        "completed", "compensating", "reconcile_required", "failed",
    },
    "compensating": {"rolled_back", "reconcile_required", "failed"},
    "completed": set(),
    "rolled_back": set(),
    "reconcile_required": {
        "resuming", "compensating", "rolled_back", "failed", "cancelled",
    },
    "failed": set(),
    "cancelled": set(),
}


class HITLTransitionError(ValueError):
    def __init__(self, code):
        self.code = str(code)
        super().__init__(self.code)


@dataclass(frozen=True)
class CompensatingAction:
    action_type: str
    resource: str
    idempotency_key: str
    payload: dict = field(default_factory=dict)

    def __post_init__(self):
        for name in ("action_type", "resource", "idempotency_key"):
            if not str(getattr(self, name) or "").strip():
                raise ValueError("compensating_action_field_required:" + name)

    def to_dict(self):
        return {
            "action_type": self.action_type,
            "resource": self.resource,
            "idempotency_key": self.idempotency_key,
            "payload": dict(self.payload),
        }

    @classmethod
    def from_dict(cls, value):
        payload = dict(value or {})
        return cls(**payload)


@dataclass(frozen=True)
class PendingSideEffect:
    effect_id: str
    tool_name: str
    resource_domain: str
    input_hash: str
    idempotency_key: str
    compensating_action: CompensatingAction | None = None

    def __post_init__(self):
        for name in (
            "effect_id",
            "tool_name",
            "resource_domain",
            "input_hash",
            "idempotency_key",
        ):
            if not str(getattr(self, name) or "").strip():
                raise ValueError("side_effect_field_required:" + name)

    @property
    def compensatable(self):
        return self.compensating_action is not None

    def to_dict(self):
        return {
            "effect_id": self.effect_id,
            "tool_name": self.tool_name,
            "resource_domain": self.resource_domain,
            "input_hash": self.input_hash,
            "idempotency_key": self.idempotency_key,
            "compensating_action": (
                self.compensating_action.to_dict()
                if self.compensating_action else None
            ),
        }

    @classmethod
    def from_dict(cls, value):
        payload = dict(value or {})
        action = payload.get("compensating_action")
        payload["compensating_action"] = (
            CompensatingAction.from_dict(action)
            if action else None
        )
        return cls(**payload)


@dataclass(frozen=True)
class HumanTask:
    task_id: str
    run_id: str
    node_id: str
    approval_id: str
    state: str
    plan_hash: str
    checkpoint_id: str
    side_effect: PendingSideEffect
    expires_at: str = ""
    lease_id: str = ""
    lease_expires_at: str = ""
    actor: str = ""
    reason: str = ""
    created_at: str = ""
    updated_at: str = ""
    version: int = 1

    def __post_init__(self):
        if self.state not in HUMAN_TASK_STATES:
            raise ValueError("human_task_state_invalid")

    def to_dict(self):
        return {
            "schema_version": HITL_SCHEMA_VERSION,
            "task_id": self.task_id,
            "run_id": self.run_id,
            "node_id": self.node_id,
            "approval_id": self.approval_id,
            "state": self.state,
            "plan_hash": self.plan_hash,
            "checkpoint_id": self.checkpoint_id,
            "side_effect": self.side_effect.to_dict(),
            "expires_at": self.expires_at,
            "lease_id": self.lease_id,
            "lease_expires_at": self.lease_expires_at,
            "actor": self.actor,
            "reason": self.reason,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "version": int(self.version),
        }


def validate_transition(current, target):
    current = str(current or "")
    target = str(target or "")
    if current not in HUMAN_TASK_STATES:
        raise HITLTransitionError("invalid_current_state")
    if target not in HUMAN_TASK_STATES:
        raise HITLTransitionError("invalid_target_state")
    if target not in TRANSITIONS.get(current, set()):
        raise HITLTransitionError(
            "invalid_transition:{}->{}".format(current, target)
        )
    return target


__all__ = [
    "CompensatingAction",
    "HITLTransitionError",
    "HUMAN_TASK_STATES",
    "HumanTask",
    "PendingSideEffect",
    "TRANSITIONS",
    "validate_transition",
]
