"""Legacy compatibility layer for the former SkillContract API.

Canonical runtime constraints live in ``task_profiles.TaskProfile``.
Skill methodology lives in ``skill_descriptors.SkillDescriptor``.
This module is retained only for old callers and should not receive new
authorization behavior.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class SkillContract:
    """Deprecated compatibility name; use TaskProfile for new code."""

    skill_id: str
    version: str
    name: str
    description: str
    task_types: tuple
    recommended_tools: tuple
    max_steps: int = 3
    max_tool_calls_per_step: int = 4
    required_evidence: tuple = ()
    instructions: str = ""
    metadata: dict = field(default_factory=dict)

    def __post_init__(self):
        if not str(self.skill_id or "").strip():
            raise ValueError("skill_id_required")
        if not str(self.version or "").strip():
            raise ValueError("skill_version_required")
        if int(self.max_steps) <= 0:
            raise ValueError("skill_max_steps_invalid")
        if int(self.max_tool_calls_per_step) <= 0:
            raise ValueError("skill_tool_budget_invalid")

    def to_dict(self):
        return {
            "skill_id": self.skill_id,
            "version": self.version,
            "name": self.name,
            "description": self.description,
            "task_types": list(self.task_types),
            "recommended_tools": list(self.recommended_tools),
            "max_steps": int(self.max_steps),
            "max_tool_calls_per_step": int(
                self.max_tool_calls_per_step
            ),
            "required_evidence": list(self.required_evidence),
            "instructions": self.instructions,
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True)
class ResolvedSkill:
    contract: SkillContract
    allowed_tools: tuple

    def to_dict(self):
        return {
            **self.contract.to_dict(),
            "allowed_tools": list(self.allowed_tools),
        }


class SkillRegistry:
    """Deprecated compatibility name; use TaskProfileRegistry."""

    def __init__(self, contracts=()):
        self._contracts = {}
        for contract in contracts:
            self.register(contract)

    def register(self, contract):
        if not isinstance(contract, SkillContract):
            raise ValueError("invalid_skill_contract")
        if contract.skill_id in self._contracts:
            raise ValueError("duplicate_skill")
        self._contracts[contract.skill_id] = contract
        return contract

    def get(self, skill_id):
        item = self._contracts.get(str(skill_id or ""))
        if item is None:
            raise KeyError("skill_not_found")
        return item

    def resolve_for_agent(self, skill_id, card):
        contract = self.get(skill_id)
        card_tasks = set(getattr(card, "task_types", ()) or ())
        if not card_tasks.intersection(contract.task_types):
            raise ValueError("skill_task_type_mismatch")
        card_tools = set(getattr(card, "allowed_tools", ()) or ())
        allowed_tools = tuple(
            tool for tool in contract.recommended_tools
            if tool in card_tools
        )
        if not allowed_tools:
            raise ValueError("skill_has_no_authorized_tools")
        return ResolvedSkill(
            contract=contract,
            allowed_tools=allowed_tools,
        )

    def list_public(self):
        return [
            self._contracts[key].to_dict()
            for key in sorted(self._contracts)
        ]

    @classmethod
    def default(cls):
        return cls((
            SkillContract(
                skill_id="workspace_readonly_review_v1",
                version="1.0.0",
                name="工作台只读巡检",
                description=(
                    "读取工作台和数据库健康后给出简明中文结论，"
                    "不执行任何写入。"
                ),
                task_types=(
                    "operations_readonly",
                    "tool_loop_readonly",
                ),
                recommended_tools=(
                    "workspace.snapshot.read",
                    "database.health.read",
                ),
                max_steps=3,
                max_tool_calls_per_step=2,
                required_evidence=("workspace_snapshot",),
                instructions=(
                    "先读取工作台快照；只有需要核对持久化与存储健康时"
                    "再读取数据库健康。不得调用写入工具。"
                ),
            ),
        ))


__all__ = [
    "ResolvedSkill",
    "SkillContract",
    "SkillRegistry",
]
