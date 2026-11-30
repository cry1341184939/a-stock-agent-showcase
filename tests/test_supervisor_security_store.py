from __future__ import annotations

import sys
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = ROOT / "agent-workspace"
if str(WORKSPACE) not in sys.path:
    sys.path.insert(0, str(WORKSPACE))

from harness.supervisor.approvals import ApprovalService
from harness.repair.store import RepairStore
from harness.supervisor.security_models import CapabilityGrant
from harness.supervisor.security_store import SecurityStore


class SecurityStoreTests(unittest.TestCase):
    def test_approval_requires_matching_plan_and_is_single_use(self):
        with TemporaryDirectory() as temp:
            store = SecurityStore(Path(temp))
            service = ApprovalService(store)
            approval = service.create(
                plan_hash="sha256:plan",
                capability_grants=(
                    CapabilityGrant("ledger.write", "portfolio/etf"),
                ),
                expires_at="2099-01-01T00:00:00+08:00",
            )
            confirmed = service.confirm(
                approval.approval_id,
                "sha256:plan",
            )
            self.assertEqual(confirmed.status, "confirmed")
            consumed = service.consume(approval.approval_id)
            self.assertEqual(consumed.status, "used")
            with self.assertRaises(ValueError):
                service.consume(approval.approval_id)

    def test_approval_plan_mismatch_is_rejected(self):
        with TemporaryDirectory() as temp:
            service = ApprovalService(SecurityStore(Path(temp)))
            approval = service.create(
                plan_hash="sha256:a",
                capability_grants=(
                    CapabilityGrant("ledger.write", "portfolio/etf"),
                ),
                expires_at="2099-01-01T00:00:00+08:00",
            )
            with self.assertRaises(ValueError):
                service.confirm(approval.approval_id, "sha256:b")

    def test_expired_approval_is_rejected(self):
        with TemporaryDirectory() as temp:
            service = ApprovalService(SecurityStore(Path(temp)))
            approval = service.create(
                plan_hash="sha256:a",
                capability_grants=(
                    CapabilityGrant("ledger.write", "portfolio/etf"),
                ),
                expires_at="2000-01-01T00:00:00+08:00",
            )
            with self.assertRaises(ValueError):
                service.confirm(approval.approval_id, "sha256:a")

    def test_concurrent_consume_only_one_succeeds(self):
        for store_factory in (
            lambda root: SecurityStore(root),
            lambda root: RepairStore(Path(root) / "repair.db"),
        ):
            with self.subTest(store=store_factory):
                with TemporaryDirectory() as temp:
                    service = ApprovalService(store_factory(temp))
                    approval = service.create(
                        plan_hash="sha256:plan",
                        capability_grants=(
                            CapabilityGrant(
                                "ledger.write",
                                "portfolio/stock",
                            ),
                        ),
                        expires_at="2099-01-01T00:00:00+08:00",
                    )
                    service.confirm(
                        approval.approval_id,
                        "sha256:plan",
                    )
                    barrier = threading.Barrier(2)

                    def consume():
                        barrier.wait()
                        try:
                            service.consume(approval.approval_id)
                            return True
                        except (KeyError, ValueError):
                            return False

                    with ThreadPoolExecutor(max_workers=2) as executor:
                        results = list(
                            executor.map(lambda _: consume(), (0, 1))
                        )
                    self.assertEqual(sum(results), 1)


if __name__ == "__main__":
    unittest.main()
