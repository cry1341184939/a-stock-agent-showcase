from __future__ import annotations

import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = ROOT / "agent-workspace"
if str(WORKSPACE) not in sys.path:
    sys.path.insert(0, str(WORKSPACE))

from harness.supervisor.artifacts import ArtifactStore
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
        "agent_id": "stock_strategy_agent",
        "tool_name": "strategy.apply",
        "requested_capabilities": (
            CapabilityGrant(
                "strategy.production.write",
                "strategy/production/*",
            ),
        ),
        "risk_class": "high",
        "mode": "enforce",
        "plan_hash": "plan_1",
        "release_id": "release_1",
    }
    values.update(changes)
    return PolicyRequest(**values)


class ReleaseBindingTests(unittest.TestCase):
    def test_approval_release_mismatch_is_rejected(self):
        approval = ApprovalRecord(
            approval_id="approval_1",
            plan_hash="plan_1",
            release_id="release_old",
            capability_grants=(
                CapabilityGrant(
                    "strategy.production.write",
                    "strategy/production/*",
                ),
            ),
            status="confirmed",
            expires_at="2099-01-01T00:00:00+08:00",
        )
        result = PolicyEngine().evaluate(
            request(),
            approval=approval,
        )
        self.assertEqual(
            result.reason_code,
            "approval_release_mismatch",
        )

    def test_matching_release_is_allowed(self):
        approval = ApprovalRecord(
            approval_id="approval_1",
            plan_hash="plan_1",
            release_id="release_1",
            capability_grants=(
                CapabilityGrant(
                    "strategy.production.write",
                    "strategy/production/*",
                ),
            ),
            status="confirmed",
            expires_at="2099-01-01T00:00:00+08:00",
        )
        result = PolicyEngine().evaluate(
            request(approval_id="approval_1"),
            approval=approval,
        )
        self.assertEqual(result.decision, "allow")

    def test_artifact_manifest_has_release_and_verified_time(self):
        with TemporaryDirectory() as temp:
            store = ArtifactStore(Path(temp))
            manifest = store.publish(
                artifact_type="verification_report",
                producer_agent="leader_verification_agent",
                producer_run="run_child_1",
                content={
                    "candidate_artifact_id": "artifact_leader",
                    "verdict": "pass",
                    "checks": ["observe_only"],
                    "counterexamples": [],
                    "warnings": [],
                    "failures": [],
                },
                release_id="release_1",
                last_verified_at="2026-11-21T10:00:00+08:00",
                verification_state="verified",
            )
            self.assertEqual(manifest["release_id"], "release_1")
            self.assertEqual(
                manifest["last_verified_at"],
                "2026-11-21T10:00:00+08:00",
            )
            self.assertEqual(
                manifest["display_times"]["last_verified_at"],
                "2026-11-21T10:00:00+08:00",
            )


if __name__ == "__main__":
    unittest.main()
