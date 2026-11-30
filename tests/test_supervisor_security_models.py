from __future__ import annotations

import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = ROOT / "agent-workspace"
if str(WORKSPACE) not in sys.path:
    sys.path.insert(0, str(WORKSPACE))

from harness.supervisor.capabilities import grant_satisfied, scope_within
from harness.supervisor.security_models import CapabilityGrant, PolicyRequest


class SecurityModelTests(unittest.TestCase):
    def test_exact_and_child_scope_are_allowed(self):
        allowed = CapabilityGrant("research.inbox.write", "research/inbox/*")
        exact = CapabilityGrant(
            "research.inbox.write", "research/inbox/batch_1"
        )
        self.assertTrue(
            scope_within("research/inbox/batch_1", allowed.resource_scope)
        )
        self.assertTrue(grant_satisfied(exact, allowed))

    def test_sibling_scope_is_rejected(self):
        allowed = CapabilityGrant("ledger.write", "portfolio/etf")
        requested = CapabilityGrant("ledger.write", "portfolio/stock")
        self.assertFalse(grant_satisfied(requested, allowed))

    def test_unknown_capability_is_rejected(self):
        with self.assertRaises(ValueError):
            CapabilityGrant("production.everything", "*")

    def test_policy_request_serializes_grants(self):
        request = PolicyRequest(
            run_id="run_1",
            node_id="node_1",
            agent_id="operations_agent",
            tool_name="operations.snapshot.read",
            requested_capabilities=(
                CapabilityGrant("workspace.read", "*"),
            ),
            risk_class="read_only",
            mode="shadow",
        )
        payload = request.to_dict()
        self.assertEqual(
            payload["requested_capabilities"][0]["capability"],
            "workspace.read",
        )


if __name__ == "__main__":
    unittest.main()
