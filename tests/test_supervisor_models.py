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


class SupervisorModelTests(unittest.TestCase):
    def test_agent_card_has_schema_and_budget(self):
        card = models.AgentCard(
            agent_id="fake_success_agent",
            version="1.0.0",
            name="成功测试 Agent",
            description="用于验证正常任务",
            task_types=("demo_success",),
            allowed_tools=("fake.progress",),
            capabilities=(CapabilityGrant("workspace.read", "*"),),
            lifecycle_status="sandbox",
            budget=models.AgentBudget(max_seconds=30),
        )
        payload = card.to_dict()
        self.assertEqual(payload["schema_version"], 1)
        self.assertEqual(payload["budget"]["max_seconds"], 30)

    def test_contract_rejects_permission_expansion(self):
        contract = models.TaskContract(
            contract_id="contract_1",
            parent_run_id="run_parent",
            child_run_id="run_child",
            agent_id="fake_success_agent",
            agent_version="1.0.0",
            objective="演示",
            capabilities=(CapabilityGrant("code.write", "*"),),
            acceptance_criteria=("必须完成",),
            budget=models.AgentBudget(),
        )
        with self.assertRaises(ValueError):
            contracts.validate_contract(
                contract,
                (CapabilityGrant("workspace.read", "*"),),
            )

    def test_task_graph_rejects_unknown_dependency(self):
        node = models.TaskNode(
            node_id="node_a",
            parent_run_id="run_parent",
            child_run_id="run_child",
            agent_id="fake_success_agent",
            objective="演示",
            depends_on=("missing",),
        )
        with self.assertRaises(ValueError):
            contracts.validate_task_graph([node])

    def test_empty_acceptance_criteria_is_rejected(self):
        contract = models.TaskContract(
            contract_id="contract_1",
            parent_run_id="run_parent",
            child_run_id="run_child",
            agent_id="fake_success_agent",
            agent_version="1.0.0",
            objective="演示",
            capabilities=(),
            acceptance_criteria=(),
            budget=models.AgentBudget(),
        )
        with self.assertRaises(ValueError):
            contracts.validate_contract(contract, ())

    def test_invalid_workflow_phase_transition_is_rejected(self):
        with self.assertRaisesRegex(
            ValueError,
            "invalid_workflow_phase_transition",
        ):
            models.require_phase_transition("plan", "done")
        self.assertEqual(
            models.require_phase_transition("plan", "execute"),
            "execute",
        )


if __name__ == "__main__":
    unittest.main()
