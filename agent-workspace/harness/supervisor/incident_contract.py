from __future__ import annotations

import uuid
from dataclasses import asdict, dataclass
from datetime import datetime

from .governance_scopes import scope_for_agent


EXTERNAL_ACTION_STATES = {
    "none",
    "known",
    "unknown",
    "may_have_occurred",
}
INCIDENT_STATUSES = {
    "pending",
    "diagnosing",
    "executing",
    "verifying",
    "resolved",
    "failed",
}


def _required(name, value):
    text = str(value or "").strip()
    if not text:
        raise ValueError(name + "_required")
    return text


@dataclass(frozen=True)
class IncidentContract:
    incident_id: str
    symptom: str
    impact_scope: str
    external_action_state: str
    owner: str
    governance_scope: str
    next_action: str
    last_verified_at: str
    rollbackability: str
    status: str
    created_at: str

    @classmethod
    def create(
        cls,
        symptom,
        impact_scope,
        external_action_state,
        owner,
        next_action,
        last_verified_at,
        rollbackability,
        status="pending",
    ):
        owner = _required("owner", owner)
        governance_scope = scope_for_agent(owner)
        external_action_state = _required(
            "external_action_state",
            external_action_state,
        )
        if external_action_state not in EXTERNAL_ACTION_STATES:
            raise ValueError("invalid_external_action_state")
        if status not in INCIDENT_STATUSES:
            raise ValueError("invalid_incident_status")
        last_verified_at = _required(
            "last_verified_at",
            last_verified_at,
        )
        datetime.fromisoformat(last_verified_at)
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        return cls(
            incident_id="incident_" + uuid.uuid4().hex,
            symptom=_required("symptom", symptom),
            impact_scope=_required("impact_scope", impact_scope),
            external_action_state=external_action_state,
            owner=owner,
            governance_scope=governance_scope,
            next_action=_required("next_action", next_action),
            last_verified_at=last_verified_at,
            rollbackability=_required(
                "rollbackability",
                rollbackability,
            ),
            status=status,
            created_at=now,
        )

    def to_dict(self):
        return asdict(self)


__all__ = [
    "EXTERNAL_ACTION_STATES",
    "INCIDENT_STATUSES",
    "IncidentContract",
]
