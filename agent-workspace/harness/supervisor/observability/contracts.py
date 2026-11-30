from __future__ import annotations

import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime


OBSERVABILITY_SCHEMA_VERSION = 2


def _now():
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


@dataclass(frozen=True)
class ModelUsage:
    provider: str = ""
    model: str = ""
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    cost_amount: float | None = None
    cost_currency: str = ""
    cost_source: str = "unavailable"
    token_source: str = "provider"

    def __post_init__(self):
        for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
            value = getattr(self, key)
            if value is not None and (not isinstance(value, int) or value < 0):
                raise ValueError("invalid_token_count")
        if self.cost_amount is not None and (
            not isinstance(self.cost_amount, (int, float))
            or self.cost_amount < 0
            or not self.cost_currency
        ):
            raise ValueError("invalid_cost_amount")
        if self.token_source not in {"provider", "estimate", "unavailable"}:
            raise ValueError("invalid_token_source")
        if self.cost_source not in {"provider", "estimated", "unavailable"}:
            raise ValueError("invalid_cost_source")

    def to_dict(self):
        return asdict(self)


@dataclass(frozen=True)
class ObservationEvent:
    event_id: str
    run_id: str
    trace_id: str
    span_id: str
    kind: str
    status: str
    parent_span_id: str = ""
    node_id: str = ""
    agent_id: str = ""
    actor: str = "system"
    occurred_at: str = ""
    duration_ms: float | None = None
    error_code: str = ""
    trust_level: str = "system_derived"
    input_hash: str = ""
    output_hash: str = ""
    step_id: str = ""
    step_kind: str = ""
    route_id: str = ""
    selected_model: str = ""
    route_reason: str = ""
    retrieval_id: str = ""
    query_hash: str = ""
    source_scope: str = ""
    tool_card_version: str = ""
    input_schema_hash: str = ""
    output_schema_hash: str = ""
    approval_id: str = ""
    checkpoint_id: str = ""
    side_effect_id: str = ""
    lease_id: str = ""
    attempt: int = 1
    payload: dict = field(default_factory=dict)
    usage: ModelUsage | None = None
    schema_version: int = OBSERVABILITY_SCHEMA_VERSION

    def __post_init__(self):
        for key in ("event_id", "run_id", "trace_id", "span_id", "kind", "status"):
            if not str(getattr(self, key) or "").strip():
                raise ValueError("observation_field_required:" + key)
        if self.schema_version != OBSERVABILITY_SCHEMA_VERSION:
            raise ValueError("observation_schema_version_invalid")
        if not self.occurred_at:
            object.__setattr__(self, "occurred_at", _now())

    def to_dict(self):
        payload = {
            key: getattr(self, key)
            for key in self.__dataclass_fields__
        }
        payload["occurred_at"] = self.occurred_at
        if isinstance(self.usage, ModelUsage):
            payload["usage"] = self.usage.to_dict()
        return payload

    @classmethod
    def new(cls, **values):
        values.setdefault("event_id", "evt_" + uuid.uuid4().hex)
        return cls(**values)


@dataclass(frozen=True)
class TaskEvaluation:
    evaluation_id: str
    run_id: str
    label: str
    actor: str
    reason: str
    created_at: str = ""

    def __post_init__(self):
        if self.label not in {"expected_action", "misoperation", "business_error"}:
            raise ValueError("evaluation_label_invalid")
        for key in ("evaluation_id", "run_id", "actor", "reason"):
            if not str(getattr(self, key) or "").strip():
                raise ValueError("evaluation_field_required:" + key)

    def to_dict(self):
        payload = asdict(self)
        payload["created_at"] = self.created_at or _now()
        return payload


__all__ = [
    "ModelUsage",
    "OBSERVABILITY_SCHEMA_VERSION",
    "ObservationEvent",
    "TaskEvaluation",
]
