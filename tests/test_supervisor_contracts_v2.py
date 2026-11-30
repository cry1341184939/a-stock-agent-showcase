from __future__ import annotations

import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = ROOT / "agent-workspace"
if str(WORKSPACE) not in sys.path:
    sys.path.insert(0, str(WORKSPACE))

from harness.supervisor import contracts, models
from harness.supervisor.security_models import CapabilityGrant


def card():
    return models.AgentCard(
        agent_id="test_agent",
        version="2.0.0",
        name="测试Agent",
        description="安全合同测试",
        lifecycle_status="sandbox",
        capabilities=(
            CapabilityGrant("research.read", "*"),
            CapabilityGrant(
                "research.sandbox.write",
                "research_sandbox.db",
            ),
        ),
        allowed_tools=("research.snapshot.read",),
        task_types=("research_snapshot",),
    )


class ContractV2Tests(unittest.TestCase):
    def test_agent_card_validates_lifecycle_and_tools(self):
        validated = contracts.validate_agent_card(card())
        self.assertEqual(validated.lifecycle_status, "sandbox")

    def test_unknown_tool_name_is_rejected(self):
        value = models.AgentCard(
            agent_id="bad",
            version="1.0.0",
            name="错误",
            description="错误",
            lifecycle_status="sandbox",
            capabilities=(CapabilityGrant("workspace.read", "*"),),
            allowed_tools=("arbitrary shell",),
        )
        with self.assertRaises(ValueError):
            contracts.validate_agent_card(value)

    def test_contract_tool_must_be_in_card_and_parent(self):
        contract = models.TaskContract(
            contract_id="c1",
            parent_run_id="p1",
            child_run_id="ch1",
            agent_id="test_agent",
            agent_version="2.0.0",
            objective="读取研究",
            allowed_tools=("research.snapshot.read",),
            capabilities=(CapabilityGrant("research.read", "*"),),
            acceptance_criteria=("返回候选",),
        )
        contracts.validate_contract(
            contract,
            parent_capabilities=(
                CapabilityGrant("research.read", "*"),
            ),
            parent_tools=("research.snapshot.read",),
            card=card(),
        )

    def test_contract_cannot_use_tool_outside_parent(self):
        contract = models.TaskContract(
            contract_id="c1",
            parent_run_id="p1",
            child_run_id="ch1",
            agent_id="test_agent",
            agent_version="2.0.0",
            objective="读取研究",
            allowed_tools=("research.snapshot.read",),
            capabilities=(CapabilityGrant("research.read", "*"),),
            acceptance_criteria=("返回候选",),
        )
        with self.assertRaises(ValueError):
            contracts.validate_contract(
                contract,
                parent_capabilities=(
                    CapabilityGrant("research.read", "*"),
                ),
                parent_tools=(),
                card=card(),
            )

    def test_high_risk_contract_requires_plan_hash(self):
        high_card = models.AgentCard(
            agent_id="ledger_agent",
            version="1.0.0",
            name="账本测试Agent",
            description="高风险合同测试",
            lifecycle_status="production",
            capabilities=(
                CapabilityGrant("ledger.write", "portfolio/etf"),
            ),
            allowed_tools=("ledger.append_fill",),
            task_types=("ledger_fill",),
        )
        high = models.TaskContract(
            contract_id="c2",
            parent_run_id="p1",
            child_run_id="ch2",
            agent_id="ledger_agent",
            agent_version="1.0.0",
            objective="写账本",
            allowed_tools=("ledger.append_fill",),
            capabilities=(
                CapabilityGrant("ledger.write", "portfolio/etf"),
            ),
            acceptance_criteria=("写入成功",),
            risk_class="high",
        )
        with self.assertRaisesRegex(ValueError, "plan_hash_required"):
            contracts.validate_contract(
                high,
                parent_capabilities=(
                    CapabilityGrant("ledger.write", "portfolio/etf"),
                ),
                parent_tools=("ledger.append_fill",),
                card=high_card,
            )


if __name__ == "__main__":
    unittest.main()
