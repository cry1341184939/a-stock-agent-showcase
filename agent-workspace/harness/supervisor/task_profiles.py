from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class TaskProfile:
    """Execution constraints for a task; authorization remains in AgentCard."""

    profile_id: str
    version: str
    name: str
    description: str
    task_types: tuple
    recommended_tools: tuple
    skill_ids: tuple = ()
    max_steps: int = 3
    max_tool_calls_per_step: int = 4
    required_evidence: tuple = ()
    metadata: dict = field(default_factory=dict)

    def __post_init__(self):
        if not str(self.profile_id or "").strip():
            raise ValueError("profile_id_required")
        if not str(self.version or "").strip():
            raise ValueError("profile_version_required")
        if int(self.max_steps) <= 0:
            raise ValueError("profile_max_steps_invalid")
        if int(self.max_tool_calls_per_step) <= 0:
            raise ValueError("profile_tool_budget_invalid")

    def to_dict(self):
        return {
            "profile_id": self.profile_id,
            "version": self.version,
            "name": self.name,
            "description": self.description,
            "task_types": list(self.task_types),
            "recommended_tools": list(self.recommended_tools),
            "skill_ids": list(self.skill_ids),
            "max_steps": int(self.max_steps),
            "max_tool_calls_per_step": int(
                self.max_tool_calls_per_step
            ),
            "required_evidence": list(self.required_evidence),
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True)
class ResolvedTaskProfile:
    profile: TaskProfile
    allowed_tools: tuple

    def to_dict(self):
        return {
            **self.profile.to_dict(),
            "allowed_tools": list(self.allowed_tools),
        }


class TaskProfileRegistry:
    def __init__(self, profiles=()):
        self._profiles = {}
        for profile in profiles:
            self.register(profile)

    def register(self, profile):
        if not isinstance(profile, TaskProfile):
            raise ValueError("invalid_task_profile")
        if profile.profile_id in self._profiles:
            raise ValueError("duplicate_task_profile")
        self._profiles[profile.profile_id] = profile
        return profile

    def get(self, profile_id):
        profile = self._profiles.get(str(profile_id or ""))
        if profile is None:
            raise KeyError("task_profile_not_found")
        return profile

    def resolve_for_agent(self, profile_id, card):
        profile = self.get(profile_id)
        card_tasks = set(getattr(card, "task_types", ()) or ())
        if not card_tasks.intersection(profile.task_types):
            raise ValueError("task_profile_type_mismatch")
        card_tools = set(getattr(card, "allowed_tools", ()) or ())
        allowed_tools = tuple(
            tool for tool in profile.recommended_tools
            if tool in card_tools
        )
        if not allowed_tools:
            raise ValueError("task_profile_has_no_authorized_tools")
        return ResolvedTaskProfile(
            profile=profile,
            allowed_tools=allowed_tools,
        )

    def list_public(self):
        return [
            self._profiles[key].to_dict()
            for key in sorted(self._profiles)
        ]

    @classmethod
    def default(cls):
        return cls((
            TaskProfile(
                profile_id="workspace_readonly_review_v1",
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
                skill_ids=("workspace_readonly_review",),
                max_steps=3,
                max_tool_calls_per_step=2,
                required_evidence=("workspace_snapshot",),
            ),
        ))


__all__ = [
    "ResolvedTaskProfile",
    "TaskProfile",
    "TaskProfileRegistry",
]
