from __future__ import annotations

from dataclasses import asdict, dataclass, field

from .capabilities import (
    ALL_CAPABILITIES,
    HIGH_RISK_CAPABILITIES,
    normalize_scope,
    require_capability,
)


SECURITY_SCHEMA_VERSION = 1


def _dict(payload):
    return {**asdict(payload), "schema_version": SECURITY_SCHEMA_VERSION}


@dataclass(frozen=True)
class CapabilityGrant:
    capability: str
    resource_scope: str = "*"
    expires_at: str = ""

    def __post_init__(self):
        require_capability(self.capability)
        object.__setattr__(
            self,
            "resource_scope",
            normalize_scope(self.resource_scope),
        )

    def to_dict(self):
        return _dict(self)

    @classmethod
    def from_dict(cls, value):
        payload = dict(value or {})
        payload.pop("schema_version", None)
        return cls(**payload)


@dataclass(frozen=True)
class PolicyRequest:
    run_id: str
    node_id: str
    agent_id: str
    tool_name: str
    requested_capabilities: tuple = ()
    risk_class: str = "read_only"
    mode: str = "shadow"
    governance_scope: str = ""
    dry_run: bool = False
    plan_hash: str = ""
    approval_id: str = ""
    release_id: str = ""

    def to_dict(self):
        payload = _dict(self)
        payload["requested_capabilities"] = [
            item.to_dict() for item in self.requested_capabilities
        ]
        return payload


@dataclass(frozen=True)
class PolicyDecision:
    decision: str
    reason_code: str
    reason_text: str
    scope: str = ""
    policy_version: str = "agent-security-v1"

    @property
    def is_high_risk(self):
        return self.decision == "require_user_confirmation"

    def to_dict(self):
        return _dict(self)


@dataclass(frozen=True)
class ApprovalRecord:
    approval_id: str
    plan_hash: str
    release_id: str = ""
    capability_grants: tuple = ()
    status: str = "pending"
    created_at: str = ""
    expires_at: str = ""
    confirmed_at: str = ""
    used_at: str = ""

    @classmethod
    def from_dict(cls, value):
        payload = dict(value or {})
        payload.pop("schema_version", None)
        payload["capability_grants"] = tuple(
            CapabilityGrant.from_dict(item)
            for item in payload.get("capability_grants") or ()
        )
        return cls(**payload)

    def to_dict(self):
        payload = _dict(self)
        payload["capability_grants"] = [
            item.to_dict() for item in self.capability_grants
        ]
        return payload


@dataclass(frozen=True)
class ToolIntent:
    tool_name: str
    run_id: str
    node_id: str
    agent_id: str
    requested_capabilities: tuple = ()
    inputs: dict = field(default_factory=dict)
    dry_run: bool = False
    idempotency_key: str = ""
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

    def to_dict(self):
        payload = _dict(self)
        payload["requested_capabilities"] = [
            item.to_dict() for item in self.requested_capabilities
        ]
        return payload


@dataclass(frozen=True)
class ToolResult:
    ok: bool
    status: str
    summary: str
    output: dict = field(default_factory=dict)
    error_code: str = ""
    may_have_written: bool = False

    def to_dict(self):
        return _dict(self)


@dataclass(frozen=True)
class WriteJob:
    job_id: str
    resource_domain: str
    idempotency_key: str
    plan_hash: str
    payload: dict = field(default_factory=dict)
    status: str = "queued"
    attempt: int = 0
    result: dict = field(default_factory=dict)
    created_at: str = ""
    updated_at: str = ""
    lease_owner: str = ""
    lease_expires_at: str = ""

    def to_dict(self):
        return _dict(self)


__all__ = [
    "SECURITY_SCHEMA_VERSION",
    "ALL_CAPABILITIES",
    "HIGH_RISK_CAPABILITIES",
    "CapabilityGrant",
    "PolicyRequest",
    "PolicyDecision",
    "ApprovalRecord",
    "ToolIntent",
    "ToolResult",
    "WriteJob",
]
