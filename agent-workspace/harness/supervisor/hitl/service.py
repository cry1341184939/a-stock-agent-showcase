from __future__ import annotations

from datetime import datetime

from harness.contracts import stable_hash

from .contracts import (
    HITLTransitionError,
    HumanTask,
    PendingSideEffect,
)


class HITLService:
    def __init__(self, store, approvals=None):
        self.store = store
        self.approvals = approvals

    def request(
        self,
        *,
        run_id,
        node_id,
        approval_id,
        plan_hash,
        checkpoint_id,
        side_effect,
        expires_at="",
    ):
        if not isinstance(side_effect, PendingSideEffect):
            raise TypeError("pending_side_effect_required")
        task_id = "hitl_" + stable_hash({
            "run_id": str(run_id),
            "node_id": str(node_id),
            "approval_id": str(approval_id),
            "plan_hash": str(plan_hash),
            "checkpoint_id": str(checkpoint_id),
            "effect_id": side_effect.effect_id,
        })[:24]
        now = datetime.now().astimezone().isoformat(timespec="milliseconds")
        task = HumanTask(
            task_id=task_id,
            run_id=str(run_id),
            node_id=str(node_id),
            approval_id=str(approval_id or ""),
            state="awaiting_user",
            plan_hash=str(plan_hash or ""),
            checkpoint_id=str(checkpoint_id or ""),
            side_effect=side_effect,
            expires_at=str(expires_at or ""),
            actor="system",
            reason="approval_requested",
            created_at=now,
            updated_at=now,
            version=1,
        )
        return self.store.create(
            task,
            initial_states=(
                ("", "requested"),
                ("requested", "checkpointed"),
                ("checkpointed", "awaiting_user"),
            ),
        )

    def approve(self, task_id, *, actor, plan_hash, reason="user_confirmed"):
        task = self.store.get(task_id)
        if task.state != "awaiting_user":
            raise HITLTransitionError("task_not_awaiting_user")
        if not task.plan_hash or task.plan_hash != str(plan_hash):
            raise HITLTransitionError("approval_plan_mismatch")
        if self.approvals is not None and task.approval_id:
            approval = self.approvals.get(task.approval_id)
            if approval.status == "pending":
                approval = self.approvals.confirm(
                    task.approval_id,
                    task.plan_hash,
                )
            if approval.status not in {"confirmed", "used"}:
                raise HITLTransitionError("approval_not_confirmed")
        return self.store.transition(
            task_id,
            "approved",
            actor=actor,
            reason=reason,
            payload={"plan_hash": task.plan_hash},
        )

    def reject(self, task_id, *, actor, reason):
        task = self.store.get(task_id)
        return self.store.transition(
            task_id,
            "rejected",
            actor=actor,
            reason=reason,
            expected_lease_id=task.lease_id,
        )

    def resume(self, task_id, *, owner_id, lease_seconds=60):
        return self.store.claim_lease(
            task_id,
            owner_id=owner_id,
            lease_seconds=lease_seconds,
        )

    def mark_executing(self, task_id, *, lease_id):
        return self.store.transition(
            task_id,
            "executing",
            actor=lease_id,
            reason="side_effect_started",
            expected_lease_id=lease_id,
            require_lease=True,
        )

    def mark_verifying(self, task_id, *, lease_id):
        return self.store.transition(
            task_id,
            "verifying",
            actor=lease_id,
            reason="side_effect_committed",
            expected_lease_id=lease_id,
            require_lease=True,
        )

    def mark_completed(self, task_id, *, lease_id, result=None):
        return self.store.transition(
            task_id,
            "completed",
            actor=lease_id,
            reason="verification_passed",
            payload=dict(result or {}),
            expected_lease_id=lease_id,
            require_lease=True,
        )

    def mark_unknown(self, task_id, *, lease_id, reason):
        return self.store.transition(
            task_id,
            "reconcile_required",
            actor=lease_id,
            reason=reason,
            expected_lease_id=lease_id,
        )

    def rollback(self, task_id, *, reason, executor):
        task = self.store.get(task_id)
        if task.state in {
            "rolled_back", "rejected", "expired", "cancelled",
        }:
            raise HITLTransitionError("task_not_rollbackable")
        if task.side_effect.compensating_action is None:
            return self.store.transition(
                task_id,
                "reconcile_required",
                actor="system",
                reason="side_effect_not_compensatable",
            )
        action = task.side_effect.compensating_action
        self.store.transition(
            task_id,
            "compensating",
            actor="system",
            reason=reason,
            payload={"action": action.to_dict()},
        )
        try:
            result = dict(executor(action) or {})
        except Exception as exc:
            return self.store.transition(
                task_id,
                "reconcile_required",
                actor="system",
                reason="compensation_exception:" + type(exc).__name__,
            )
        if (
            result.get("ok") is not True
            or str(result.get("outcome") or "").lower() == "unknown"
        ):
            return self.store.transition(
                task_id,
                "reconcile_required",
                actor="system",
                reason="compensation_failed",
                payload=result,
            )
        return self.store.transition(
            task_id,
            "rolled_back",
            actor="system",
            reason="compensation_committed",
            payload=result,
        )

    def expire_due(self):
        return self.store.expire_due()

    def metrics(self):
        return self.store.metrics()

    def health(self):
        return self.store.health()


__all__ = ["HITLService"]
