from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class SkillDescriptor:
    """Reusable method knowledge; it never grants tool permissions."""

    skill_id: str
    version: str
    name: str
    description: str
    instructions: str = ""
    task_types: tuple = ()
    recommended_tools: tuple = ()
    metadata: dict = field(default_factory=dict)

    def __post_init__(self):
        if not str(self.skill_id or "").strip():
            raise ValueError("skill_id_required")
        if not str(self.version or "").strip():
            raise ValueError("skill_version_required")

    def to_dict(self):
        return {
            "skill_id": self.skill_id,
            "version": self.version,
            "name": self.name,
            "description": self.description,
            "instructions": self.instructions,
            "task_types": list(self.task_types),
            "recommended_tools": list(self.recommended_tools),
            "metadata": dict(self.metadata),
        }


__all__ = ["SkillDescriptor"]
