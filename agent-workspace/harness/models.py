# -*- coding: utf-8 -*-
"""Run、Tool、State、Trace、Policy、Replay 的稳定契约。"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field

from .contracts import SCHEMA_VERSION


class ContractModel:
    def to_dict(self):
        payload = asdict(self)
        payload["schema_version"] = SCHEMA_VERSION
        return payload


@dataclass(frozen=True)
class Run(ContractModel):
    run_id: str
    scenario_id: str
    scenario_hash: str
    idempotency_key: str
    created_at: str
    updated_at: str = ""
    status: str = "created"
    permission_mode: str = "standard"
    terminal_reason: str | None = None

    def to_dict(self):
        payload = super().to_dict()
        payload["updated_at"] = self.updated_at or self.created_at
        return payload


@dataclass(frozen=True)
class ToolSpec(ContractModel):
    name: str
    description: str
    permission: str
    version: str = "1.0.0"
    timeout_ms: int = 3000
    deterministic: bool = True
    error_codes: tuple = ()
    input_schema: dict = field(default_factory=dict)
    output_schema: dict = field(default_factory=dict)


@dataclass(frozen=True)
class ToolResult(ContractModel):
    ok: bool
    output: dict = field(default_factory=dict)
    error_code: str = ""
    error_message: str = ""
    evidence_refs: list = field(default_factory=list)
    duration_ms: int = 0


@dataclass(frozen=True)
class State(ContractModel):
    run_id: str
    scenario_hash: str
    stage: str = ""
    completed_stages: list = field(default_factory=list)
    artifacts: dict = field(default_factory=dict)
    tool_results: dict = field(default_factory=dict)
    retry_counts: dict = field(default_factory=dict)
    resume_token: str = ""
    updated_at: str = ""


@dataclass(frozen=True)
class TraceEvent(ContractModel):
    event_id: str
    run_id: str
    sequence: int
    kind: str
    occurred_at: str = ""
    actor: str = "engine"
    status: str = "started"
    summary: str = ""
    evidence_refs: list = field(default_factory=list)
    duration_ms: int = 0
    payload: dict = field(default_factory=dict)

    def __post_init__(self):
        if self.sequence < 1:
            raise ValueError("invalid_trace_sequence")


@dataclass(frozen=True)
class PolicyDecision(ContractModel):
    decision_id: str
    reason: str
    decision: str = "deny"
    policy_version: str = "harness-policy-v1"
    scope: str = "unknown"
    expires_at: str | None = None


@dataclass(frozen=True)
class ReplayReport(ContractModel):
    source_result_hash: str
    replay_result_hash: str
    status: str
    differences: list = field(default_factory=list)


__all__ = [
    "Run",
    "ToolSpec",
    "ToolResult",
    "State",
    "TraceEvent",
    "PolicyDecision",
    "ReplayReport",
]
