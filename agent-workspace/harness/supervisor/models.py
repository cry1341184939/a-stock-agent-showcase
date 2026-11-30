from __future__ import annotations

from dataclasses import asdict, dataclass, field


SCHEMA_VERSION = 1
AGENT_LIFECYCLES = {
    "planned",
    "read_only",
    "sandbox",
    "candidate",
    "production",
    "degraded",
    "offline",
    "quarantined",
    "retired",
}

WORKFLOW_PHASES = {
    "plan",
    "execute",
    "verify",
    "done",
    "reconcile",
    "cancelled",
    "failed",
}
WORKFLOW_PHASE_TRANSITIONS = {
    "plan": {"execute", "reconcile", "cancelled", "failed"},
    "execute": {"verify", "reconcile", "cancelled", "failed"},
    "verify": {"done", "reconcile", "cancelled", "failed"},
    "done": set(),
    "reconcile": {"execute", "verify", "done", "cancelled", "failed"},
    "cancelled": set(),
    "failed": {"reconcile", "execute", "cancelled"},
}


def require_phase_transition(current, target):
    current = str(current or "plan")
    target = str(target or "")
    if current not in WORKFLOW_PHASES:
        raise ValueError("invalid_workflow_phase")
    if target == current and target:
        return target
    if target not in WORKFLOW_PHASE_TRANSITIONS.get(current, set()):
        raise ValueError(
            "invalid_workflow_phase_transition:{}->{}".format(
                current,
                target,
            )
        )
    return target


class ContractModel:
    def to_dict(self):
        payload = asdict(self)
        payload["schema_version"] = SCHEMA_VERSION
        return payload


@dataclass(frozen=True)
class AgentBudget(ContractModel):
    max_seconds: int = 60
    max_attempts: int = 2
    max_model_calls: int = 20
    max_parallel_tools: int = 2


@dataclass(frozen=True)
class AgentCard(ContractModel):
    agent_id: str
    version: str
    name: str
    description: str
    governance_scope: str = ""
    task_types: tuple = ()
    allowed_tools: tuple = ()
    capabilities: tuple = ()
    lifecycle_status: str = "planned"
    input_schemas: dict = field(default_factory=dict)
    output_schemas: dict = field(default_factory=dict)
    tool_manifest_version: str = ""
    budget: AgentBudget = field(default_factory=AgentBudget)
    monitor_profile: str = "read_only_recover_once"
    risk_profile: str = "read_only"
    health: str = "available"

    @property
    def permissions(self):
        return tuple(sorted({item.capability for item in self.capabilities}))


@dataclass(frozen=True)
class TaskContract(ContractModel):
    contract_id: str
    parent_run_id: str
    child_run_id: str
    agent_id: str
    agent_version: str
    objective: str
    task_type: str = ""
    governance_scope: str = ""
    allowed_tools: tuple = ()
    capabilities: tuple = ()
    input_schema: str = ""
    input_schema_hash: str = ""
    output_schema: str = ""
    risk_class: str = "read_only"
    approval_policy: str = "none"
    required_approval_id: str = ""
    plan_hash: str = ""
    release_id: str = ""
    data_as_of: str = ""
    resource_domains: tuple = ()
    dry_run_required: bool = False
    acceptance_criteria: tuple = ()
    required_artifacts: tuple = ()
    optional_artifacts: tuple = ()
    inputs: dict = field(default_factory=dict)
    budget: AgentBudget = field(default_factory=AgentBudget)
    deadline: str = ""

    @property
    def permissions(self):
        return tuple(sorted({item.capability for item in self.capabilities}))


@dataclass(frozen=True)
class TaskNode(ContractModel):
    node_id: str
    parent_run_id: str
    child_run_id: str
    agent_id: str
    objective: str
    task_type: str = ""
    depends_on: tuple = ()
    required_artifacts: tuple = ()
    contract: dict = field(default_factory=dict)
    status: str = "queued"
    execution_status: str = "queued"
    workflow_phase: str = "plan"
    attempt: int = 0
    progress: dict = field(default_factory=dict)
    result: dict = field(default_factory=dict)
    error_code: str = ""
    error_message: str = ""
    created_at: str = ""
    updated_at: str = ""


@dataclass(frozen=True)
class ProgressEvent(ContractModel):
    run_id: str
    agent_id: str
    stage: str
    current_step: str
    completed_steps: int = 0
    total_steps: int = 0
    current_tool: str = ""
    last_success_summary: str = ""
    retry_count: int = 0
    elapsed_seconds: int = 0
    progress_signature: str = ""
    heartbeat_at: str = ""
    last_progress_at: str = ""
    warnings: list = field(default_factory=list)


@dataclass(frozen=True)
class AgentResult(ContractModel):
    status: str
    summary: str
    artifacts: list = field(default_factory=list)
    evidence_refs: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    conflicts: list = field(default_factory=list)
    needs_confirmation: bool = False
    next_actions: list = field(default_factory=list)


@dataclass(frozen=True)
class SupervisorRun(ContractModel):
    run_id: str
    scenario_id: str
    scenario_hash: str
    idempotency_key: str
    goal: str
    status: str = "created"
    execution_status: str = "queued"
    workflow_phase: str = "plan"
    execution_owner: str = ""
    heartbeat_at: str = ""
    lease_expires_at: str = ""
    checkpoint_seq: int = 0
    recovered_from_checkpoint: bool = False
    nodes: list = field(default_factory=list)
    created_at: str = ""
    updated_at: str = ""
    terminal_reason: str = ""


__all__ = [
    "SCHEMA_VERSION",
    "AGENT_LIFECYCLES",
    "WORKFLOW_PHASES",
    "WORKFLOW_PHASE_TRANSITIONS",
    "require_phase_transition",
    "AgentBudget",
    "AgentCard",
    "TaskContract",
    "TaskNode",
    "ProgressEvent",
    "AgentResult",
    "SupervisorRun",
]
