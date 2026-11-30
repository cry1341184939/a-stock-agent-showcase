from __future__ import annotations

import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = ROOT / "agent-workspace"
if str(WORKSPACE) not in sys.path:
    sys.path.insert(0, str(WORKSPACE))

from harness.supervisor.policy_engine import PolicyEngine
from harness.supervisor.security_models import (
    ApprovalRecord,
    CapabilityGrant,
    PolicyRequest,
)


def request(**changes):
    values = {
        "run_id": "run_1",
        "node_id": "node_1",
        "agent_id": "agent_1",
        "tool_name": "tool.read",
        "requested_capabilities": (
            CapabilityGrant("workspace.read", "*"),
        ),
        "risk_class": "read_only",
        "mode": "shadow",
    }
    values.update(changes)
    return PolicyRequest(**values)


class PolicyEngineTests(unittest.TestCase):
    def setUp(self):
        self.engine = PolicyEngine()

    def test_read_only_is_allowed(self):
        self.assertEqual(self.engine.evaluate(request()).decision, "allow")

    def test_high_risk_without_approval_requires_confirmation(self):
        result = self.engine.evaluate(request(
            requested_capabilities=(
                CapabilityGrant("ledger.write", "portfolio/etf"),
            ),
            risk_class="high",
            mode="enforce",
            plan_hash="sha256:plan",
        ))
        self.assertEqual(result.decision, "require_user_confirmation")

    def test_high_risk_without_plan_hash_is_denied(self):
        result = self.engine.evaluate(request(
            requested_capabilities=(
                CapabilityGrant("ledger.write", "portfolio/etf"),
            ),
            risk_class="high",
            mode="enforce",
        ))
        self.assertEqual(result.decision, "deny")
        self.assertEqual(result.reason_code, "plan_hash_required")

    def test_matching_confirmation_allows_high_risk(self):
        approval = ApprovalRecord(
            approval_id="approval_1",
            plan_hash="sha256:plan",
            capability_grants=(
                CapabilityGrant("ledger.write", "portfolio/etf"),
            ),
            status="confirmed",
            expires_at="2099-01-01T00:00:00+08:00",
        )
        result = self.engine.evaluate(request(
            requested_capabilities=(
                CapabilityGrant("ledger.write", "portfolio/etf"),
            ),
            risk_class="high",
            mode="enforce",
            plan_hash="sha256:plan",
            approval_id="approval_1",
        ), approval=approval)
        self.assertEqual(result.decision, "allow")

    def test_dry_run_never_reports_real_write(self):
        result = self.engine.evaluate(request(
            requested_capabilities=(
                CapabilityGrant(
                    "strategy.candidate.write",
                    "strategy_sandbox/*",
                ),
            ),
            dry_run=True,
        ))
        self.assertEqual(result.decision, "dry_run_only")

    def test_high_risk_dry_run_needs_no_approval(self):
        result = self.engine.evaluate(request(
            requested_capabilities=(
                CapabilityGrant(
                    "ledger.write",
                    "portfolio/stock",
                ),
            ),
            risk_class="high",
            plan_hash="sha256:plan",
            dry_run=True,
        ))
        self.assertEqual(result.decision, "dry_run_only")

    def test_secret_use_is_permanently_forbidden(self):
        with self.assertRaisesRegex(ValueError, "forbidden_capability"):
            CapabilityGrant("secret.use", "*")

    def test_shadow_never_authorizes_real_side_effect(self):
        result = self.engine.evaluate(request(
            requested_capabilities=(
                CapabilityGrant(
                    "strategy.candidate.write",
                    "strategy_sandbox/*",
                ),
            ),
            risk_class="sandbox",
            mode="shadow",
        ))
        self.assertEqual(result.decision, "dry_run_only")
        self.assertEqual(
            result.reason_code,
            "shadow_side_effect_blocked",
        )

    def test_sandbox_capability_requires_sandbox_risk_class(self):
        result = self.engine.evaluate(request(
            requested_capabilities=(
                CapabilityGrant(
                    "strategy.candidate.write",
                    "strategy_sandbox/*",
                ),
            ),
            risk_class="read_only",
            mode="enforce",
        ))
        self.assertEqual(result.decision, "deny")
        self.assertEqual(result.reason_code, "risk_class_mismatch")

    def test_sandbox_capability_is_allowed_in_enforce_when_declared(self):
        result = self.engine.evaluate(request(
            requested_capabilities=(
                CapabilityGrant(
                    "strategy.candidate.write",
                    "strategy_sandbox/*",
                ),
            ),
            risk_class="sandbox",
            mode="enforce",
        ))
        self.assertEqual(result.decision, "allow")


if __name__ == "__main__":
    unittest.main()
