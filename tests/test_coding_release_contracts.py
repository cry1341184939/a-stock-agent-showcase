from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = ROOT / "agent-workspace"
if str(WORKSPACE) not in sys.path:
    sys.path.insert(0, str(WORKSPACE))

from harness.coding.release_contracts import (
    CodingMissionSpec,
    MissionTransitionError,
    normalize_agent_turns,
    transition_mission,
    validate_relative_release_path,
)
from harness.coding.release_store import CodingReleaseStore
from harness.repair.contracts import freeze_bundle, validate_frozen_bundle


def _bundle():
    return {
        "schema_version": 1,
        "repair_bundle_id": "bundle_release_1",
        "incident_id": "incident_release_1",
        "risk_class": "yellow",
        "affected_resources": [{"domain": "project:code"}],
        "root_cause": "planned_change",
        "reproduction": {"summary": "目标测试先失败"},
        "change_set": {
            "file_changes": [{
                "path": "modules/example.py",
                "change_type": "replace",
                "replacement_file": "files/modules/example.py",
            }],
        },
        "execution_steps": [{
            "step_id": "replace_1",
            "action": "file.replace",
            "arguments": ["modules/example.py"],
            "declared_writes": ["modules/example.py"],
        }],
        "verification_plan": {"checks": ["health"]},
        "rollback_plan": [],
        "preconditions": {"baseline_sha256": "a" * 64},
        "abort_conditions": ["health_check_failed"],
        "approval_requirements": {"exact_action_id": True},
        "created_at": "2026-11-25T23:30:00+08:00",
        "expires_at": "2026-11-26T00:30:00+08:00",
    }


class CodingReleaseContractTests(unittest.TestCase):
    def test_mission_spec_persists_hermes_contract(self):
        mission = CodingMissionSpec(
            mission_id="mission_hermes",
            goal="修复局部函数",
            scope_profile="agent_app",
            allowed_paths=(
                "agent-workspace/backend/example.py",
                "tests/test_example.py",
            ),
            test_commands=({
                "command_id": "focused",
                "argv": [
                    "python",
                    "-m",
                    "unittest",
                    "tests.test_example",
                ],
            },),
            coding_model="cn:deepseek-v4.1-flash",
            coding_reasoning_effort="medium",
            failure_evidence="AssertionError: expected 1",
            target_hints=("parse_value",),
            max_agent_turns=16,
            verification_notes="Windows full suite PASS",
        )
        payload = mission.to_dict()

        self.assertEqual(payload["coding_model"], "cn:deepseek-v4.1-flash")
        self.assertEqual(payload["coding_reasoning_effort"], "medium")
        self.assertEqual(payload["max_agent_turns"], 16)
        self.assertEqual(payload["failure_evidence"], "AssertionError: expected 1")
        self.assertNotIn("planner_model", payload)
        self.assertNotIn("writer_model", payload)
        self.assertNotIn("execution_mode", payload)

    def test_mission_accepts_full_scope_and_bounded_turn_budget(self):
        mission = CodingMissionSpec(
            mission_id="mission_1",
            goal="修复测试并部署",
            scope_profile="full",
            allowed_paths=("modules/example.py", "tests/test_example.py"),
            service_targets=("agent_backend",),
            max_agent_turns=99,
        )

        self.assertEqual(mission.scope_profile, "full")
        self.assertEqual(mission.max_agent_turns, 48)
        self.assertEqual(mission.service_targets, ("agent_backend",))

    def test_mission_bounds_low_default_and_invalid_turn_budgets(self):
        default = CodingMissionSpec(
            mission_id="mission_default",
            goal="默认轮次",
            scope_profile="agent_app",
            allowed_paths=("modules/example.py",),
        )
        with self.assertRaisesRegex(
            ValueError,
            "coding_max_agent_turns_invalid",
        ):
            CodingMissionSpec(
                mission_id="mission_low",
                goal="低轮次",
                scope_profile="agent_app",
                allowed_paths=("modules/example.py",),
                max_agent_turns=1,
            )
        self.assertEqual(default.to_dict()["max_agent_turns"], 24)
        self.assertEqual(
            normalize_agent_turns(normalize_agent_turns(99)),
            48,
        )
        with self.assertRaises(ValueError):
            CodingMissionSpec(
                mission_id="mission_invalid",
                goal="非法轮次",
                scope_profile="agent_app",
                allowed_paths=("modules/example.py",),
                max_agent_turns="not-a-number",
            )

    def test_mission_rejects_protected_and_escaping_paths(self):
        for value in (
            "../secret.txt",
            "C:/Windows/system.ini",
            "governance.db",
            "data_store.db",
            ".env",
        ):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    validate_relative_release_path(value)

    def test_mission_state_machine_rejects_skips(self):
        self.assertEqual(
            transition_mission("planning", "coding"),
            "coding",
        )
        self.assertEqual(
            transition_mission("requested", "snapshotting"),
            "snapshotting",
        )
        with self.assertRaises(MissionTransitionError):
            transition_mission("requested", "deploying")

    def test_release_bundle_uses_release_action_prefix(self):
        payload = _bundle()
        payload["bundle_kind"] = "release"
        frozen = freeze_bundle(payload, action_prefix="release")
        self.assertTrue(frozen["action_id"].startswith("release_"))
        self.assertTrue(validate_frozen_bundle(frozen))

    def test_release_store_mission_events_are_hash_chained(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            store = CodingReleaseStore(Path(temp_dir) / "coding_release.db")
            store.create_mission({
                "mission_id": "mission_store_1",
                "goal": "修复测试",
                "scope_profile": "agent_app",
                "state": "requested",
                "payload": {"allowed_paths": ["modules/example.py"]},
            })
            store.transition_mission(
                "mission_store_1",
                "snapshotting",
                actor="system",
                reason="snapshot_started",
            )
            events = store.mission_events("mission_store_1")
            self.assertEqual(
                [item["to_state"] for item in events],
                ["requested", "snapshotting"],
            )
            self.assertTrue(store.verify_mission_events("mission_store_1"))


if __name__ == "__main__":
    unittest.main()
