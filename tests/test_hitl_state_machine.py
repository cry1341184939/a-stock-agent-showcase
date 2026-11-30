from __future__ import annotations

import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = ROOT / "agent-workspace"
if str(WORKSPACE) not in sys.path:
    sys.path.insert(0, str(WORKSPACE))

from harness.supervisor.hitl.contracts import (
    CompensatingAction,
    HITLTransitionError,
    PendingSideEffect,
)
from harness.supervisor.hitl.service import HITLService
from harness.supervisor.hitl.store import HITLStore
from harness.supervisor.approvals import ApprovalService
from harness.supervisor.security_store import SecurityStore
from harness.supervisor.security_models import CapabilityGrant


def future(seconds=600):
    return (
        datetime.now().astimezone() + timedelta(seconds=seconds)
    ).isoformat(timespec="seconds")


def side_effect(**changes):
    values = {
        "effect_id": "effect_1",
        "tool_name": "strategy.candidate.write",
        "resource_domain": "strategy_sandbox",
        "input_hash": "sha256:input",
        "idempotency_key": "idem_1",
        "compensating_action": CompensatingAction(
            action_type="delete_candidate",
            resource="strategy_sandbox/candidate_1",
            idempotency_key="comp_1",
        ),
    }
    values.update(changes)
    return PendingSideEffect(**values)


class HITLStateMachineTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.path = Path(self.temp.name) / "hitl.db"
        self.store = HITLStore(self.path)
        self.service = HITLService(self.store)

    def tearDown(self):
        self.temp.cleanup()

    def task(self, **changes):
        values = {
            "run_id": "run_1",
            "node_id": "node_1",
            "approval_id": "approval_1",
            "plan_hash": "sha256:plan",
            "checkpoint_id": "cp_1",
            "side_effect": side_effect(),
            "expires_at": future(),
        }
        values.update(changes)
        return self.service.request(**values)

    def test_request_creates_checkpointed_awaiting_task(self):
        task = self.task()
        self.assertEqual(task.state, "awaiting_user")
        self.assertEqual(task.checkpoint_id, "cp_1")
        self.assertEqual(task.side_effect.effect_id, "effect_1")
        events = self.store.events(task.task_id)
        self.assertEqual(
            [item["to_state"] for item in events],
            ["requested", "checkpointed", "awaiting_user"],
        )
        self.assertTrue(all(item["event_hash"] for item in events))

    def test_invalid_transition_is_rejected(self):
        task = self.task()
        with self.assertRaises(HITLTransitionError):
            self.store.transition(
                task.task_id,
                "completed",
                actor="test",
                reason="skip",
            )

    def test_cross_process_lease_allows_only_one_resumer(self):
        task = self.task()
        self.service.approve(
            task.task_id,
            actor="reviewer",
            plan_hash="sha256:plan",
        )
        second_store = HITLStore(self.path)
        second_service = HITLService(second_store)
        first = self.service.resume(
            task.task_id,
            owner_id="process_a",
            lease_seconds=60,
        )
        self.assertEqual(first.state, "resuming")
        with self.assertRaisesRegex(HITLTransitionError, "lease_active"):
            second_service.resume(
                task.task_id,
                owner_id="process_b",
                lease_seconds=60,
            )
        loaded = second_store.get(task.task_id)
        self.assertEqual(loaded.lease_id, "process_a")

    def test_expired_approval_is_denied_and_metrics_count_invalid(self):
        task = self.task(expires_at=future(-1))
        expired = self.service.expire_due()
        self.assertEqual(expired, 1)
        self.assertEqual(self.store.get(task.task_id).state, "expired")
        metrics = self.service.metrics()
        self.assertEqual(metrics["approval_pass_rate"], 0.0)
        self.assertEqual(metrics["invalid_approval_ratio"], 100.0)

    def test_compensating_action_rolls_back_once(self):
        task = self.task()
        self.service.approve(
            task.task_id,
            actor="reviewer",
            plan_hash="sha256:plan",
        )
        calls = []
        result = self.service.rollback(
            task.task_id,
            reason="post_verify_failed",
            executor=lambda action: calls.append(action.to_dict()) or {"ok": True},
        )
        self.assertEqual(result.state, "rolled_back")
        self.assertEqual(len(calls), 1)
        with self.assertRaises(HITLTransitionError):
            self.service.rollback(
                task.task_id,
                reason="duplicate",
                executor=lambda action: {"ok": True},
            )

    def test_non_compensatable_side_effect_requires_reconcile(self):
        task = self.task(side_effect=side_effect(
            compensating_action=None,
        ))
        self.service.approve(
            task.task_id,
            actor="reviewer",
            plan_hash="sha256:plan",
        )
        result = self.service.rollback(
            task.task_id,
            reason="unknown_write",
            executor=lambda action: {"ok": True},
        )
        self.assertEqual(result.state, "reconcile_required")

    def test_unknown_compensation_result_requires_reconcile(self):
        task = self.task()
        self.service.approve(
            task.task_id,
            actor="reviewer",
            plan_hash="sha256:plan",
        )
        result = self.service.rollback(
            task.task_id,
            reason="compensation_unknown",
            executor=lambda action: {
                "outcome": "unknown",
                "may_have_written": True,
            },
        )
        self.assertEqual(result.state, "reconcile_required")

    def test_task_loss_and_reconcile_metrics_are_not_conflated(self):
        task = self.task()
        self.service.approve(
            task.task_id,
            actor="reviewer",
            plan_hash="sha256:plan",
        )
        lease = "process_metrics"
        self.service.resume(task.task_id, owner_id=lease)
        self.service.mark_executing(task.task_id, lease_id=lease)
        self.service.mark_unknown(
            task.task_id,
            lease_id=lease,
            reason="write_outcome_unknown",
        )

        metrics = self.service.metrics()
        self.assertEqual(metrics["task_loss_rate"], 0.0)
        self.assertEqual(metrics["unresolved_reconcile_ratio"], 100.0)
        self.assertEqual(metrics["unresolved"], 1)

    def test_event_store_is_append_only(self):
        task = self.task()
        with self.store.connection() as connection:
            with self.assertRaisesRegex(Exception, "append_only"):
                connection.execute(
                    "UPDATE human_task_events SET event_hash='bad' "
                    "WHERE task_id=?",
                    (task.task_id,),
                )

    def test_approve_confirms_existing_security_approval(self):
        security = SecurityStore(Path(self.temp.name) / "security")
        approvals = ApprovalService(security)
        approval = approvals.create(
            "sha256:plan",
            [CapabilityGrant("ledger.write", "portfolio/stock")],
            future(),
        )
        service = HITLService(self.store, approvals=approvals)
        task = service.request(
            run_id="run_2",
            node_id="node_2",
            approval_id=approval.approval_id,
            plan_hash="sha256:plan",
            checkpoint_id="cp_2",
            side_effect=side_effect(effect_id="effect_2"),
            expires_at=future(),
        )
        approved = service.approve(
            task.task_id,
            actor="user",
            plan_hash="sha256:plan",
        )
        self.assertEqual(approved.state, "approved")
        self.assertEqual(
            approvals.get(approval.approval_id).status,
            "confirmed",
        )

    def test_event_hash_chain_verification(self):
        task = self.task()
        self.assertTrue(self.store.verify_events(task.task_id))


if __name__ == "__main__":
    unittest.main()
