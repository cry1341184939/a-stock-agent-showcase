from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = ROOT / "agent-workspace"
if str(WORKSPACE) not in sys.path:
    sys.path.insert(0, str(WORKSPACE))

from harness.supervisor.policy_engine import PolicyEngine
from harness.supervisor.security_store import SecurityStore
from harness.supervisor.security_models import (
    ApprovalRecord,
    CapabilityGrant,
    ToolIntent,
)
from harness.supervisor.tool_broker import (
    AgentToolGateway,
    ToolBroker,
    ToolManifest,
)


class ToolBrokerTests(unittest.TestCase):
    def setUp(self):
        self.broker = ToolBroker(PolicyEngine())
        self.broker.register(
            ToolManifest(
                tool_name="workspace.snapshot.read",
                version="1.0.0",
                required_capabilities=("workspace.read",),
                resource_domain="workspace",
                read_only=True,
                evidence_ids=("workspace_snapshot",),
            ),
            lambda intent: {"ok": True, "value": 1},
        )

    def intent(self, **changes):
        values = {
            "tool_name": "workspace.snapshot.read",
            "run_id": "run_1",
            "node_id": "node_1",
            "agent_id": "operations_agent",
            "requested_capabilities": (
                CapabilityGrant("workspace.read", "*"),
            ),
        }
        values.update(changes)
        return ToolIntent(**values)

    def test_registered_read_tool_runs(self):
        result = self.broker.invoke(
            self.intent(),
            allowed_tools=("workspace.snapshot.read",),
            mode="shadow",
        )
        self.assertEqual(result.status, "succeeded")
        self.assertEqual(result.output["value"], 1)

    def test_telemetry_call_is_saved_as_readable_json_record(self):
        with tempfile.TemporaryDirectory() as temp:
            telemetry = SecurityStore(Path(temp))
            broker = ToolBroker(
                PolicyEngine(),
                telemetry=telemetry,
            )
            broker.register(
                ToolManifest(
                    tool_name="workspace.snapshot.read",
                    version="1.0.0",
                    required_capabilities=("workspace.read",),
                    resource_domain="workspace",
                    read_only=True,
                ),
                lambda intent: {"ok": True, "value": 1},
            )
            result = broker.invoke(
                self.intent(),
                allowed_tools=("workspace.snapshot.read",),
                mode="shadow",
            )

            self.assertEqual(result.status, "succeeded")
            rows = telemetry.list("tool_calls")
            self.assertEqual(len(rows), 1)
            self.assertEqual(
                rows[0]["tool_name"],
                "workspace.snapshot.read",
            )
            self.assertEqual(rows[0]["attempt"], 1)
            self.assertEqual(rows[0]["status"], "succeeded")

    def test_unknown_tool_is_denied(self):
        result = self.broker.invoke(
            self.intent(tool_name="arbitrary.shell"),
            allowed_tools=("workspace.snapshot.read",),
            mode="shadow",
        )
        self.assertEqual(result.status, "denied")
        self.assertEqual(result.error_code, "tool_not_registered")

    def test_contract_mismatch_is_denied(self):
        result = self.broker.invoke(
            self.intent(),
            allowed_tools=(),
            mode="shadow",
        )
        self.assertEqual(result.error_code, "tool_not_in_contract")

    def test_tool_capability_must_be_declared(self):
        result = self.broker.invoke(
            self.intent(requested_capabilities=()),
            allowed_tools=("workspace.snapshot.read",),
            mode="shadow",
        )
        self.assertEqual(result.error_code, "tool_capability_missing")

    def test_catalog_exposes_schema_without_executor(self):
        catalog = self.broker.catalog(
            allowed_tools=("workspace.snapshot.read",),
        )
        self.assertEqual(len(catalog), 1)
        item = catalog[0]
        self.assertEqual(item["tool_name"], "workspace.snapshot.read")
        self.assertEqual(item["provider_id"], "internal")
        self.assertEqual(item["evidence_ids"], ["workspace_snapshot"])
        self.assertIn("input_schema", item)
        self.assertIn("output_schema", item)
        self.assertNotIn("executor", item)
        self.assertEqual(
            self.broker.providers.catalog()[0]["provider_id"],
            "internal",
        )
        json.dumps(item)

    def test_catalog_filters_tools_outside_contract(self):
        catalog = self.broker.catalog(allowed_tools=())
        self.assertEqual(catalog, [])

    def test_agent_tool_gateway_is_the_canonical_broker_name(self):
        self.assertIs(AgentToolGateway, ToolBroker)

    def test_tool_timeout_returns_timed_out(self):
        broker = ToolBroker(PolicyEngine())
        broker.register(
            ToolManifest(
                tool_name="slow.read",
                version="1.0.0",
                required_capabilities=("workspace.read",),
                resource_domain="workspace",
                read_only=True,
                timeout_seconds=0.05,
            ),
            lambda intent: (
                time.sleep(0.15)
                or {"ok": True}
            ),
        )
        started = time.monotonic()
        result = broker.invoke(
            ToolIntent(
                tool_name="slow.read",
                run_id="run_1",
                node_id="node_1",
                agent_id="operations_agent",
                requested_capabilities=(
                    CapabilityGrant("workspace.read", "*"),
                ),
            ),
            allowed_tools=("slow.read",),
            mode="enforce",
        )
        self.assertEqual(result.status, "timed_out")
        self.assertLess(time.monotonic() - started, 0.11)

    def test_retry_uses_bounded_backoff(self):
        delays = []
        broker = ToolBroker(
            PolicyEngine(),
            sleeper=delays.append,
        )
        calls = []

        def flaky(intent):
            calls.append(intent.tool_name)
            if len(calls) < 3:
                raise RuntimeError("temporary")
            return {"ok": True, "attempts": len(calls)}

        broker.register(
            ToolManifest(
                tool_name="flaky.read",
                version="1.0.0",
                required_capabilities=("workspace.read",),
                resource_domain="workspace",
                read_only=True,
                max_attempts=3,
                retry_backoff_seconds=0.1,
                retry_max_backoff_seconds=0.2,
                retry_jitter_seconds=0,
            ),
            flaky,
        )
        result = broker.invoke(
            ToolIntent(
                tool_name="flaky.read",
                run_id="run_1",
                node_id="node_1",
                agent_id="operations_agent",
                requested_capabilities=(
                    CapabilityGrant("workspace.read", "*"),
                ),
            ),
            allowed_tools=("flaky.read",),
            mode="enforce",
        )
        self.assertEqual(result.status, "succeeded")
        self.assertEqual(delays, [0.1, 0.2])

    def test_write_timeout_is_unknown_and_not_retried(self):
        broker = ToolBroker(PolicyEngine())
        calls = []
        broker.register(
            ToolManifest(
                tool_name="slow.write",
                version="1.0.0",
                required_capabilities=("ledger.write",),
                resource_domain="ledger",
                read_only=False,
                checkpoints_writes=True,
                timeout_seconds=0.05,
                max_attempts=3,
            ),
            lambda intent: (
                calls.append(intent.tool_name)
                or time.sleep(0.15)
                or {"ok": True}
            ),
        )
        result = broker.invoke(
            ToolIntent(
                tool_name="slow.write",
                run_id="run_1",
                node_id="node_1",
                agent_id="wechat_channel_agent",
                requested_capabilities=(
                    CapabilityGrant(
                        "ledger.write",
                        "portfolio/stock",
                    ),
                ),
            ),
            allowed_tools=("slow.write",),
            mode="enforce",
            risk_class="high",
            approval=ApprovalRecord(
                approval_id="approval_1",
                plan_hash="sha256:plan",
                capability_grants=(
                    CapabilityGrant(
                        "ledger.write",
                        "portfolio/stock",
                    ),
                ),
                status="confirmed",
                expires_at="2099-01-01T00:00:00+08:00",
            ),
            plan_hash="sha256:plan",
        )
        self.assertEqual(result.status, "unknown")
        self.assertEqual(result.error_code, "write_outcome_unknown")
        self.assertEqual(len(calls), 1)

    def test_non_checkpointed_write_is_denied_before_execution(self):
        broker = ToolBroker(PolicyEngine())
        calls = []
        broker.register(
            ToolManifest(
                tool_name="unsafe.write",
                version="1.0.0",
                required_capabilities=("ledger.write",),
                resource_domain="ledger",
                read_only=False,
                checkpoints_writes=False,
            ),
            lambda intent: calls.append(intent.tool_name),
        )
        result = broker.invoke(
            ToolIntent(
                tool_name="unsafe.write",
                run_id="run_1",
                node_id="node_1",
                agent_id="wechat_channel_agent",
                requested_capabilities=(
                    CapabilityGrant(
                        "ledger.write",
                        "portfolio/stock",
                    ),
                ),
            ),
            allowed_tools=("unsafe.write",),
            mode="enforce",
            approval=ApprovalRecord(
                approval_id="approval_1",
                plan_hash="sha256:plan",
                capability_grants=(
                    CapabilityGrant(
                        "ledger.write",
                        "portfolio/stock",
                    ),
                ),
                status="confirmed",
                expires_at="2099-01-01T00:00:00+08:00",
            ),
            plan_hash="sha256:plan",
        )

        self.assertEqual(result.status, "denied")
        self.assertEqual(result.error_code, "write_checkpoint_required")
        self.assertEqual(calls, [])

    def test_shadow_write_is_dry_run_and_has_no_side_effect(self):
        broker = ToolBroker(PolicyEngine())
        calls = []
        broker.register(
            ToolManifest(
                tool_name="sandbox.write",
                version="1.0.0",
                required_capabilities=("strategy.candidate.write",),
                resource_domain="strategy_sandbox",
                read_only=False,
                checkpoints_writes=True,
            ),
            lambda intent: calls.append(intent.inputs) or {"written": True},
        )
        result = broker.invoke(
            ToolIntent(
                tool_name="sandbox.write",
                run_id="run_1",
                node_id="node_1",
                agent_id="etf_strategy_agent",
                requested_capabilities=(
                    CapabilityGrant(
                        "strategy.candidate.write",
                        "strategy_sandbox/*",
                    ),
                ),
            ),
            allowed_tools=("sandbox.write",),
            mode="shadow",
            risk_class="sandbox",
        )
        self.assertEqual(result.status, "dry_run")
        self.assertEqual(calls, [])

    def test_structured_failure_is_recorded_as_failed(self):
        broker = ToolBroker(PolicyEngine())
        broker.register(
            ToolManifest(
                tool_name="structured.read",
                version="1.0.0",
                required_capabilities=("workspace.read",),
                resource_domain="workspace",
                read_only=True,
            ),
            lambda intent: {
                "ok": False,
                "error": "read_failed",
            },
        )
        result = broker.invoke(
            ToolIntent(
                tool_name="structured.read",
                run_id="run_1",
                node_id="node_1",
                agent_id="operations_agent",
                requested_capabilities=(
                    CapabilityGrant("workspace.read", "*"),
                ),
            ),
            allowed_tools=("structured.read",),
            mode="enforce",
        )

        self.assertEqual(result.status, "failed")
        self.assertEqual(result.error_code, "tool_execution_failed")


if __name__ == "__main__":
    unittest.main()
