from __future__ import annotations

import uuid
import threading
from dataclasses import replace
from datetime import datetime

from .security_models import ApprovalRecord, CapabilityGrant


def _parse_time(value):
    if not value:
        return None
    parsed = datetime.fromisoformat(str(value))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=datetime.now().astimezone().tzinfo)
    return parsed


class ApprovalService:
    def __init__(self, store):
        self.store = store
        self._lock = threading.RLock()

    def create(
        self,
        plan_hash,
        capability_grants,
        expires_at,
        release_id="",
    ):
        grants = tuple(
            item if isinstance(item, CapabilityGrant)
            else CapabilityGrant(**item)
            for item in capability_grants
        )
        approval = ApprovalRecord(
            approval_id="approval_" + uuid.uuid4().hex,
            plan_hash=str(plan_hash),
            release_id=str(release_id or ""),
            capability_grants=grants,
            status="pending",
            created_at=datetime.now().astimezone().isoformat(timespec="seconds"),
            expires_at=str(expires_at),
        )
        self.store.save("approvals", approval.approval_id, approval.to_dict())
        return approval

    def get(self, approval_id):
        return ApprovalRecord.from_dict(
            self.store.load("approvals", approval_id)
        )

    def confirm(self, approval_id, plan_hash):
        def update(current):
            if current is None:
                raise ValueError("approval_not_found")
            approval = ApprovalRecord.from_dict(current)
            if approval.plan_hash != str(plan_hash):
                raise ValueError("approval_plan_mismatch")
            if approval.status != "pending":
                raise ValueError("approval_not_pending")
            now = datetime.now().astimezone()
            expires_at = _parse_time(approval.expires_at)
            if expires_at is not None and expires_at <= now:
                raise ValueError("approval_expired")
            return replace(
                approval,
                status="confirmed",
                confirmed_at=now.isoformat(timespec="seconds"),
            ).to_dict()

        return ApprovalRecord.from_dict(
            self._mutate(approval_id, update)
        )

    def consume(self, approval_id):
        def update(current):
            if current is None:
                raise ValueError("approval_not_found")
            approval = ApprovalRecord.from_dict(current)
            if approval.status != "confirmed" or approval.used_at:
                raise ValueError("approval_not_consumable")
            now = datetime.now().astimezone()
            expires_at = _parse_time(approval.expires_at)
            if expires_at is not None and expires_at <= now:
                raise ValueError("approval_expired")
            return replace(
                approval,
                status="used",
                used_at=now.isoformat(timespec="seconds"),
            ).to_dict()

        return ApprovalRecord.from_dict(
            self._mutate(approval_id, update)
        )

    def _mutate(self, approval_id, updater):
        with self._lock:
            mutate = getattr(self.store, "mutate", None)
            if callable(mutate):
                return mutate(
                    "approvals",
                    approval_id,
                    updater,
                )
            current = self.store.load("approvals", approval_id)
            updated = updater(current)
            self.store.save("approvals", approval_id, updated)
            return updated


__all__ = ["ApprovalService"]
