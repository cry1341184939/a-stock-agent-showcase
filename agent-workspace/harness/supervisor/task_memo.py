from __future__ import annotations

import uuid
from dataclasses import asdict, dataclass
from datetime import datetime

from .governance_scopes import scope_for_agent


@dataclass(frozen=True)
class TaskMemo:
    memo_id: str
    agent_id: str
    governance_scope: str
    task_id: str
    summary: str
    expires_at: str
    status: str = "active"

    @classmethod
    def create(cls, agent_id, task_id, summary, expires_at):
        expires_at = str(expires_at or "").strip()
        if not expires_at:
            raise ValueError("expires_at_required")
        value = str(summary or "").strip()
        if not value:
            raise ValueError("summary_required")
        task_id = str(task_id or "").strip()
        if not task_id:
            raise ValueError("task_id_required")
        agent_id = str(agent_id or "").strip()
        return cls(
            memo_id="task_memo_" + uuid.uuid4().hex,
            agent_id=agent_id,
            governance_scope=scope_for_agent(agent_id),
            task_id=task_id,
            summary=value,
            expires_at=expires_at,
        )

    def is_active(self, now):
        if self.status != "active":
            return False
        current = (
            datetime.fromisoformat(now)
            if isinstance(now, str)
            else now
        )
        expires = datetime.fromisoformat(self.expires_at)
        if current.tzinfo is None and expires.tzinfo is not None:
            current = current.astimezone()
        if expires.tzinfo is None and current.tzinfo is not None:
            expires = expires.astimezone()
        return expires > current

    def to_dict(self):
        return asdict(self)


__all__ = ["TaskMemo"]
