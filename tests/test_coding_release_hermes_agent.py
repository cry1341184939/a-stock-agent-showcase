from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = ROOT / "agent-workspace"
if str(WORKSPACE) not in sys.path:
    sys.path.insert(0, str(WORKSPACE))

from harness.coding.coding_tools import CodingToolBroker
from harness.coding.hermes_release_agent import (
    HermesCodingReleaseAgent,
)


class FakeSandbox:
    def __init__(self):
        self.calls = []
        self.files = {
            "modules/empty.py": "",
            "modules/empty_new.py": "",
            "modules/example.py": "VALUE = 1\n",
            "tests/test_example.py": "def test_ok():\n    assert True\n",
        }

    def tool(self, mission_id, tool_name, arguments, timeout=300):
        self.calls.append(
            {
                "mission_id": mission_id,
                "tool_name": tool_name,
                "arguments": dict(arguments or {}),
            }
        )
        if tool_name == "repo.read":
            path = str((arguments or {}).get("path") or "")
            if path not in self.files:
                return {
                    "ok": False,
                    "error": "file_not_found",
                }
            return {
                "ok": True,
                "content": self.files[path],
                "total_lines": len(self.files[path].splitlines()),
            }
        if tool_name == "repo.apply_edits":
            pending = dict(self.files)
            changed_paths = []
            for item in (arguments or {}).get("edits") or []:
                path = str(item.get("path") or "")
                change_type = str(
                    item.get("change_type") or "replace"
                )
                if change_type == "create":
                    if path in pending:
                        return {
                            "ok": False,
                            "error": "structured_edit_target_exists",
                            "changed_paths": [],
                        }
                    pending[path] = str(item.get("new") or "")
                else:
                    if path not in pending:
                        return {
                            "ok": False,
                            "error": "structured_edit_not_found",
                            "changed_paths": [],
                        }
                    if change_type == "delete":
                        old = item.get("old")
                        content = pending[path]
                        if content:
                            matches = content.count(str(old or ""))
                            if matches != 1:
                                return {
                                    "ok": False,
                                    "error": (
                                        "structured_edit_ambiguous"
                                        if matches > 1
                                        else "structured_edit_not_found"
                                    ),
                                    "changed_paths": [],
                                }
                        elif old not in (None, ""):
                            return {
                                "ok": False,
                                "error": "structured_edit_not_found",
                                "changed_paths": [],
                            }
                        pending.pop(path)
                    else:
                        old = str(item.get("old") or "")
                        new = str(item.get("new") or "")
                        matches = pending[path].count(old)
                        if matches != 1:
                            return {
                                "ok": False,
                                "error": (
                                    "structured_edit_ambiguous"
                                    if matches > 1
                                    else "structured_edit_not_found"
                                ),
                                "changed_paths": [],
                            }
                        pending[path] = pending[path].replace(
                            old,
                            new,
                            1,
                        )
                changed_paths.append(path)
            self.files = pending
            return {
                "ok": True,
                "changed_paths": changed_paths,
            }
        if tool_name == "repo.patch":
            changed_paths = []
            pending = dict(self.files)
            for item in (arguments or {}).get("edits") or []:
                path = str(item.get("path") or "")
                old = str(item.get("old") or "")
                new = str(item.get("new") or "")
                matches = pending.get(path, "").count(old)
                if matches == 0:
                    return {
                        "ok": False,
                        "error": "structured_edit_not_found",
                    }
                if matches != 1:
                    return {
                        "ok": False,
                        "error": "structured_edit_ambiguous",
                    }
                pending[path] = pending[path].replace(old, new, 1)
                changed_paths.append(path)
            self.files = pending
            return {"ok": True, "changed_paths": changed_paths}
        if tool_name == "repo.write":
            path = str((arguments or {}).get("path") or "")
            self.files[path] = str((arguments or {}).get("content") or "")
            return {"ok": True, "changed_paths": [path]}
        if tool_name == "repo.delete":
            path = str((arguments or {}).get("path") or "")
            content = self.files.get(path, "")
            old = (arguments or {}).get("old")
            if content:
                if not isinstance(old, str) or not old:
                    return {
                        "ok": False,
                        "error": "structured_edit_not_found",
                    }
                matches = content.count(old)
                if matches == 0:
                    return {
                        "ok": False,
                        "error": "structured_edit_not_found",
                    }
                if matches != 1:
                    return {
                        "ok": False,
                        "error": "structured_edit_ambiguous",
                    }
            self.files.pop(path, None)
            return {"ok": True, "changed_paths": [path]}
        if tool_name == "terminal.run":
            return {
                "ok": True,
                "returncode": 0,
                "stdout": "OK",
                "stderr": "",
            }
        return {"ok": False, "error": "unexpected_tool"}

    def collect(self, mission_id):
        return {
            "ok": True,
            "changed_paths": ["modules/example.py"],
            "diff": "diff --git a/modules/example.py b/modules/example.py\n",
            "diff_hash": "a" * 64,
        }


class CodingToolBrokerTests(unittest.TestCase):
    def setUp(self):
        self.sandbox = FakeSandbox()
        self.broker = CodingToolBroker()
        self.session = self.broker.begin(
            mission_id="mission_1",
            sandbox=self.sandbox,
            allowed_paths=[
                "modules/empty.py",
                "modules/empty_new.py",
                "modules/example.py",
                "modules/new.py",
                "tests/test_example.py",
            ],
            test_commands=[
                {
                    "command_id": "focused",
                    "argv": [
                        "python",
                        "-m",
                        "unittest",
                        "tests.test_example",
                    ],
                    "cwd": ".",
                    "timeout_seconds": 60,
                }
            ],
        )

    def tearDown(self):
        self.broker.end(self.session["token"])

    def test_rejects_paths_outside_the_mission(self):
        result = self.broker.execute(
            self.session["token"],
            "coding_read",
            {"path": "config.yaml"},
        )

        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "coding_path_not_allowed")
        self.assertEqual(self.sandbox.calls, [])

    def test_rejects_control_characters_in_paths(self):
        broker = CodingToolBroker()
        session = broker.begin(
            mission_id="mission_control_path",
            sandbox=self.sandbox,
            allowed_paths=["modules"],
            test_commands=[],
        )
        result = broker.execute(
            session["token"],
            "coding_apply_edits",
            {
                "edits": [{
                    "path": (
                        "modules/evil.py\n"
                        "+++ b/modules/injected.py"
                    ),
                    "change_type": "create",
                    "new": "INJECTED = True\n",
                }]
            },
        )
        broker.end(session["token"])

        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "coding_path_invalid")
        self.assertEqual(self.sandbox.calls, [])

    def test_applies_exact_edits_and_returns_a_diff_audit(self):
        result = self.broker.execute(
            self.session["token"],
            "coding_apply_edits",
            {
                "edits": [
                    {
                        "path": "modules/example.py",
                        "old": "VALUE = 1",
                        "new": "VALUE = 2",
                    }
                ]
            },
        )

        self.assertTrue(result["ok"], result)
        self.assertEqual(result["changed_paths"], ["modules/example.py"])
        patch_calls = [
            call for call in self.sandbox.calls
            if call["tool_name"] == "repo.apply_edits"
        ]
        self.assertEqual(len(patch_calls), 1)
        self.assertEqual(
            patch_calls[0]["arguments"]["edits"],
            [{
                "path": "modules/example.py",
                "change_type": "replace",
                "old": "VALUE = 1",
                "new": "VALUE = 2",
            }],
        )

    def test_creates_a_new_file_with_a_pinned_patch(self):
        result = self.broker.execute(
            self.session["token"],
            "coding_apply_edits",
            {
                "edits": [{
                    "path": "modules/new.py",
                    "change_type": "create",
                    "new": "NEW_VALUE = 3\n",
                }]
            },
        )

        self.assertTrue(result["ok"], result)
        self.assertEqual(result["changed_paths"], ["modules/new.py"])
        write_calls = [
            call for call in self.sandbox.calls
            if call["tool_name"] == "repo.apply_edits"
        ]
        self.assertEqual(
            write_calls[0]["arguments"],
            {
                "edits": [{
                    "path": "modules/new.py",
                    "change_type": "create",
                    "new": "NEW_VALUE = 3\n",
                }],
            },
        )

    def test_creates_an_empty_file(self):
        self.sandbox.files.pop("modules/empty_new.py")

        result = self.broker.execute(
            self.session["token"],
            "coding_apply_edits",
            {
                "edits": [{
                    "path": "modules/empty_new.py",
                    "change_type": "create",
                    "new": "",
                }]
            },
        )

        self.assertTrue(result["ok"], result)
        self.assertEqual(
            result["changed_paths"],
            ["modules/empty_new.py"],
        )
        write_calls = [
            call for call in self.sandbox.calls
            if call["tool_name"] == "repo.apply_edits"
        ]
        self.assertEqual(
            write_calls[0]["arguments"],
            {
                "edits": [{
                    "path": "modules/empty_new.py",
                    "change_type": "create",
                    "new": "",
                }],
            },
        )

    def test_deletes_an_existing_file_with_a_pinned_patch(self):
        result = self.broker.execute(
            self.session["token"],
            "coding_apply_edits",
            {
                "edits": [{
                    "path": "tests/test_example.py",
                    "change_type": "delete",
                    "old": "def test_ok():\n    assert True\n",
                }]
            },
        )

        self.assertTrue(result["ok"], result)
        self.assertEqual(
            result["changed_paths"],
            ["tests/test_example.py"],
        )
        delete_calls = [
            call for call in self.sandbox.calls
            if call["tool_name"] == "repo.apply_edits"
        ]
        self.assertEqual(
            delete_calls[0]["arguments"],
            {
                "edits": [{
                    "path": "tests/test_example.py",
                    "change_type": "delete",
                    "old": "def test_ok():\n    assert True\n",
                }],
            },
        )

    def test_deletes_an_empty_file(self):
        result = self.broker.execute(
            self.session["token"],
            "coding_apply_edits",
            {
                "edits": [{
                    "path": "modules/empty.py",
                    "change_type": "delete",
                    "old": "",
                }]
            },
        )

        self.assertTrue(result["ok"], result)
        self.assertEqual(result["changed_paths"], ["modules/empty.py"])
        delete_calls = [
            call for call in self.sandbox.calls
            if call["tool_name"] == "repo.apply_edits"
        ]
        self.assertEqual(
            delete_calls[0]["arguments"],
            {
                "edits": [{
                    "path": "modules/empty.py",
                    "change_type": "delete",
                    "old": "",
                }],
            },
        )

    def test_runs_only_registered_test_commands(self):
        allowed = self.broker.execute(
            self.session["token"],
            "coding_run_tests",
            {"command_id": "focused"},
        )
        rejected = self.broker.execute(
            self.session["token"],
            "coding_run_tests",
            {"command_id": "shell"},
        )

        self.assertTrue(allowed["ok"], allowed)
        self.assertFalse(rejected["ok"])
        self.assertEqual(rejected["error"], "coding_test_command_not_allowed")

    def test_registered_nonzero_expected_exit_code_counts_as_pass(self):
        class ExpectedFailureSandbox(FakeSandbox):
            def tool(
                self,
                mission_id,
                tool_name,
                arguments,
                timeout=300,
            ):
                if tool_name == "terminal.run":
                    return {
                        "ok": False,
                        "returncode": 1,
                        "stdout": "",
                        "stderr": "expected",
                    }
                return super().tool(
                    mission_id,
                    tool_name,
                    arguments,
                    timeout=timeout,
                )

        broker = CodingToolBroker()
        session = broker.begin(
            mission_id="mission_expected_failure",
            sandbox=ExpectedFailureSandbox(),
            allowed_paths=["modules/example.py"],
            test_commands=[{
                "command_id": "expected_failure",
                "argv": ["false"],
                "expected_exit_codes": [1],
            }],
        )
        result = broker.execute(
            session["token"],
            "coding_run_tests",
            {"command_id": "expected_failure"},
        )
        broker.end(session["token"])

        self.assertTrue(result["ok"], result)
        self.assertEqual(result["returncode"], 1)
        self.assertEqual(result["status"], "passed")

    def test_registered_test_without_process_exit_code_fails_closed(self):
        class MissingExitSandbox(FakeSandbox):
            def tool(
                self,
                mission_id,
                tool_name,
                arguments,
                timeout=300,
            ):
                if tool_name == "terminal.run":
                    return {"ok": True}
                return super().tool(
                    mission_id,
                    tool_name,
                    arguments,
                    timeout=timeout,
                )

        broker = CodingToolBroker()
        session = broker.begin(
            mission_id="mission_missing_exit",
            sandbox=MissingExitSandbox(),
            allowed_paths=["modules/example.py"],
            test_commands=[{
                "command_id": "focused",
                "argv": ["python", "-m", "unittest"],
            }],
        )
        result = broker.execute(
            session["token"],
            "coding_run_tests",
            {"command_id": "focused"},
        )
        broker.end(session["token"])

        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "coding_test_returncode_missing")

    def test_registered_test_with_invalid_exit_code_fails_closed(self):
        class InvalidExitSandbox(FakeSandbox):
            def tool(
                self,
                mission_id,
                tool_name,
                arguments,
                timeout=300,
            ):
                if tool_name == "terminal.run":
                    return {"ok": True, "returncode": []}
                return super().tool(
                    mission_id,
                    tool_name,
                    arguments,
                    timeout=timeout,
                )

        broker = CodingToolBroker()
        session = broker.begin(
            mission_id="mission_invalid_exit",
            sandbox=InvalidExitSandbox(),
            allowed_paths=["modules/example.py"],
            test_commands=[{
                "command_id": "focused",
                "argv": ["python", "-m", "unittest"],
            }],
        )
        result = broker.execute(
            session["token"],
            "coding_run_tests",
            {"command_id": "focused"},
        )
        broker.end(session["token"])

        self.assertFalse(result["ok"])
        self.assertEqual(
            result["error"],
            "coding_test_returncode_invalid",
        )

    def test_malformed_arguments_return_a_structured_error(self):
        result = self.broker.execute(
            self.session["token"],
            "coding_read",
            "not-an-object",
        )

        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "coding_arguments_invalid")

    def test_structured_edit_does_not_reconstruct_large_file(self):
        class LargeFileSandbox(FakeSandbox):
            def __init__(self):
                super().__init__()
                self.files["modules/example.py"] = "\n".join(
                    "LINE_{}".format(index)
                    for index in range(1, 15001)
                )

            def tool(
                self,
                mission_id,
                tool_name,
                arguments,
                timeout=300,
            ):
                if tool_name == "repo.read":
                    path = str(arguments.get("path") or "")
                    lines = self.files[path].splitlines()
                    start = max(
                        1,
                        int(arguments.get("start_line") or 1),
                    )
                    count = max(
                        1,
                        int(arguments.get("max_lines") or 300),
                    )
                    return {
                        "ok": True,
                        "content": "\n".join(
                            lines[start - 1:start - 1 + count]
                        ),
                        "total_lines": len(lines),
                    }
                return super().tool(
                    mission_id,
                    tool_name,
                    arguments,
                    timeout=timeout,
                )

        broker = CodingToolBroker()
        session = broker.begin(
            mission_id="mission_large_file",
            sandbox=LargeFileSandbox(),
            allowed_paths=["modules/example.py"],
            test_commands=[],
        )
        result = broker.execute(
            session["token"],
            "coding_apply_edits",
            {
                "edits": [{
                    "path": "modules/example.py",
                    "old": "LINE_15000",
                    "new": "LINE_LAST",
                }]
            },
        )
        broker.end(session["token"])

        self.assertTrue(result["ok"], result)
        self.assertEqual(result["changed_paths"], ["modules/example.py"])

    def test_apply_edits_audit_omits_nested_source_text(self):
        result = self.broker.execute(
            self.session["token"],
            "coding_apply_edits",
            {
                "edits": [{
                    "path": "modules/example.py",
                    "old": "SECRET_OLD_VALUE = 1",
                    "new": "SECRET_NEW_VALUE = 2",
                }]
            },
        )
        self.assertFalse(result["ok"])
        audit = self.broker.end(self.session["token"])["audit"]
        encoded = json.dumps(audit, ensure_ascii=False)

        self.assertNotIn("SECRET_OLD_VALUE", encoded)
        self.assertNotIn("SECRET_NEW_VALUE", encoded)
        self.assertEqual(audit[0]["arguments"]["edit_count"], 1)
        self.assertEqual(
            audit[0]["arguments"]["edits"][0]["path"],
            "modules/example.py",
        )
        self.assertIn("old_sha256", audit[0]["arguments"]["edits"][0])

    def test_audit_snapshot_is_available_without_ending_the_session(self):
        self.broker.execute(
            self.session["token"],
            "coding_read",
            {"path": "modules/example.py"},
        )
        audit = self.broker.audit(self.session["token"])

        self.assertEqual(len(audit), 1)
        self.assertEqual(audit[0]["tool_name"], "coding_read")
        self.assertTrue(
            self.broker.execute(
                self.session["token"],
                "coding_read",
                {"path": "modules/example.py"},
            )["ok"]
        )

    def test_end_invalidates_the_mission_token(self):
        self.broker.end(self.session["token"])
        result = self.broker.execute(
            self.session["token"],
            "coding_collect_diff",
            {},
        )

        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "coding_session_not_found")

    def test_rejects_a_second_concurrent_mission_session(self):
        with self.assertRaisesRegex(
            Exception,
            "coding_session_busy",
        ):
            self.broker.begin(
                mission_id="mission_2",
                sandbox=FakeSandbox(),
                allowed_paths=["modules/example.py"],
                test_commands=[],
            )

    def test_rejects_oversized_diff_before_returning_it_to_hermes(self):
        class HugeDiffSandbox(FakeSandbox):
            def collect(self, mission_id):
                return {
                    "ok": True,
                    "changed_paths": ["modules/example.py"],
                    "diff": "x" * 120001,
                    "diff_hash": "b" * 64,
                }

        broker = CodingToolBroker()
        session = broker.begin(
            mission_id="mission_huge",
            sandbox=HugeDiffSandbox(),
            allowed_paths=["modules/example.py"],
            test_commands=[],
        )
        result = broker.execute(
            session["token"],
            "coding_collect_diff",
            {},
        )
        broker.end(session["token"])

        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "coding_diff_too_large")


class HermesCodingReleaseAgentTests(unittest.TestCase):
    def setUp(self):
        self.sandbox = FakeSandbox()

    def test_agent_runs_one_hermes_session_and_preserves_tool_audit(self):
        calls = []

        def runner(mission, session):
            calls.append((dict(mission), dict(session)))
            result = session["broker"].execute(
                session["token"],
                "coding_apply_edits",
                {
                    "edits": [
                        {
                            "path": "modules/example.py",
                            "old": "VALUE = 1",
                            "new": "VALUE = 2",
                        }
                    ]
                },
            )
            self.assertTrue(result["ok"], result)
            self.assertTrue(session["broker"].execute(
                session["token"],
                "coding_run_tests",
                {"command_id": "focused"},
            )["ok"])
            self.assertTrue(session["broker"].execute(
                session["token"],
                "coding_collect_diff",
                {},
            )["ok"])
            return {
                "ok": True,
                "summary": "Hermes completed the scoped edit.",
                "answer": "completed",
                "usage": {"input_tokens": 10, "output_tokens": 5},
                "model": "cn:deepseek-v4.1-flash",
            }

        broker = CodingToolBroker()
        agent = HermesCodingReleaseAgent(
            broker=broker,
            runner=runner,
        )
        mission = {
            "mission_id": "mission_1",
            "goal": "Change VALUE from 1 to 2.",
            "allowed_paths": ["modules/example.py"],
            "test_commands": [
                {
                    "command_id": "focused",
                    "argv": [
                        "python",
                        "-m",
                        "unittest",
                        "tests.test_example",
                    ],
                }
            ],
        }

        result = agent.run(
            mission,
            prior_observations=[{
                "tool_name": "historical_sentinel",
                "ok": True,
            }],
            sandbox=self.sandbox,
        )

        self.assertTrue(result["ok"], result)
        self.assertEqual(result["status"], "finished")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0]["mission_id"], "mission_1")
        self.assertEqual(
            [item["tool_name"] for item in result["observations"]],
            [
                "coding_apply_edits",
                "coding_run_tests",
                "coding_collect_diff",
            ],
        )

    def test_agent_returns_explicit_error_without_a_second_model_loop(self):
        runner_calls = []

        def runner(mission, session):
            runner_calls.append(mission["mission_id"])
            return {
                "ok": False,
                "error_code": "hermes_coding_http_error",
                "summary": "gateway failed",
            }

        agent = HermesCodingReleaseAgent(
            broker=CodingToolBroker(),
            runner=runner,
        )
        result = agent.run(
            {
                "mission_id": "mission_2",
                "goal": "No-op",
                "allowed_paths": ["modules/example.py"],
                "test_commands": [],
            },
            sandbox=self.sandbox,
        )

        self.assertFalse(result["ok"])
        self.assertEqual(
            result["error_code"],
            "hermes_coding_http_error",
        )
        self.assertEqual(runner_calls, ["mission_2"])

    def test_agent_preserves_request_error_when_broker_end_fails(self):
        class EndFailingBroker(CodingToolBroker):
            def end(self, token):
                super().end(token)
                raise RuntimeError("cleanup failed")

        def runner(mission, session):
            raise ValueError("model request failed")

        result = HermesCodingReleaseAgent(
            broker=EndFailingBroker(),
            runner=runner,
        ).run(
            {
                "mission_id": "mission_end_failure",
                "goal": "preserve the original failure",
                "allowed_paths": ["modules/example.py"],
                "test_commands": [],
            },
            sandbox=self.sandbox,
        )

        self.assertFalse(result["ok"])
        self.assertEqual(
            result["error_code"],
            "hermes_coding_request_error",
        )
        self.assertIn("model request failed", result["summary"])

    def test_agent_rejects_failed_test_after_diff(self):
        class FailLastTestSandbox(FakeSandbox):
            def __init__(self):
                super().__init__()
                self.test_runs = 0

            def tool(
                self,
                mission_id,
                tool_name,
                arguments,
                timeout=300,
            ):
                if tool_name == "terminal.run":
                    self.test_runs += 1
                    if self.test_runs == 1:
                        return {
                            "ok": True,
                            "returncode": 0,
                            "stdout": "OK",
                            "stderr": "",
                        }
                    return {
                        "ok": False,
                        "returncode": 1,
                        "stdout": "",
                        "stderr": "late failure",
                    }
                return super().tool(
                    mission_id,
                    tool_name,
                    arguments,
                    timeout=timeout,
                )

        sandbox = FailLastTestSandbox()

        def runner(mission, session):
            token = session["token"]
            broker = session["broker"]
            broker.execute(
                token,
                "coding_apply_edits",
                {
                    "edits": [{
                        "path": "modules/example.py",
                        "old": "VALUE = 1",
                        "new": "VALUE = 2",
                    }]
                },
            )
            broker.execute(
                token,
                "coding_run_tests",
                {"command_id": "focused"},
            )
            broker.execute(token, "coding_collect_diff", {})
            broker.execute(
                token,
                "coding_run_tests",
                {"command_id": "focused"},
            )
            return {
                "ok": True,
                "summary": "声称完成",
                "answer": "completed",
            }

        result = HermesCodingReleaseAgent(
            broker=CodingToolBroker(),
            runner=runner,
        ).run(
            {
                "mission_id": "mission_late_failure",
                "goal": "reject late failure",
                "allowed_paths": ["modules/example.py"],
                "test_commands": [{
                    "command_id": "focused",
                    "argv": ["python", "-m", "unittest"],
                }],
            },
            sandbox=sandbox,
        )

        self.assertFalse(result["ok"])
        self.assertEqual(
            result["error_code"],
            "hermes_coding_tool_evidence_incomplete",
        )

    def test_agent_requires_every_registered_test_to_pass(self):
        def runner(mission, session):
            token = session["token"]
            broker = session["broker"]
            broker.execute(
                token,
                "coding_apply_edits",
                {
                    "edits": [{
                        "path": "modules/example.py",
                        "old": "VALUE = 1",
                        "new": "VALUE = 2",
                    }]
                },
            )
            broker.execute(
                token,
                "coding_run_tests",
                {"command_id": "focused"},
            )
            broker.execute(token, "coding_collect_diff", {})
            return {
                "ok": True,
                "summary": "只跑了一项测试",
                "answer": "completed",
            }

        result = HermesCodingReleaseAgent(
            broker=CodingToolBroker(),
            runner=runner,
        ).run(
            {
                "mission_id": "mission_missing_test",
                "goal": "run all registered tests",
                "allowed_paths": ["modules/example.py"],
                "test_commands": [
                    {
                        "command_id": "focused",
                        "argv": ["python", "-m", "unittest"],
                    },
                    {
                        "command_id": "compile",
                        "argv": ["python", "-m", "py_compile"],
                    },
                ],
            },
            sandbox=self.sandbox,
        )

        self.assertFalse(result["ok"])
        self.assertEqual(
            result["error_code"],
            "hermes_coding_tool_evidence_incomplete",
        )

    def test_agent_rejects_noop_revision_without_current_edit(self):
        prior = [
            {
                "tool_name": "coding_apply_edits",
                "ok": True,
                "changed_paths": ["modules/example.py"],
            },
            {
                "tool_name": "coding_run_tests",
                "arguments": {"command_id": "focused"},
                "ok": True,
                "status": "passed",
                "returncode": 0,
                "expected_exit_codes": [0],
                "changed_paths": [],
            },
            {
                "tool_name": "coding_collect_diff",
                "ok": True,
                "changed_paths": ["modules/example.py"],
            },
        ]

        def runner(mission, session):
            token = session["token"]
            broker = session["broker"]
            broker.execute(
                token,
                "coding_run_tests",
                {"command_id": "focused"},
            )
            broker.execute(token, "coding_collect_diff", {})
            return {
                "ok": True,
                "summary": "无需继续修改，已重新验证",
                "answer": "completed",
            }

        result = HermesCodingReleaseAgent(
            broker=CodingToolBroker(),
            runner=runner,
        ).run(
            {
                "mission_id": "mission_noop_revision",
                "goal": "revalidate tested edit",
                "allowed_paths": ["modules/example.py"],
                "test_commands": [{
                    "command_id": "focused",
                    "argv": ["python", "-m", "unittest"],
                }],
            },
            prior_observations=prior,
            sandbox=self.sandbox,
        )

        self.assertFalse(result["ok"], result)
        self.assertEqual(
            result["error_code"],
            "hermes_coding_tool_evidence_incomplete",
        )

    def test_agent_rejects_success_text_without_edit_and_test_evidence(self):
        agent = HermesCodingReleaseAgent(
            broker=CodingToolBroker(),
            runner=lambda mission, session: {
                "ok": True,
                "summary": "声称完成但没有工具证据",
                "answer": "completed",
            },
        )

        result = agent.run(
            {
                "mission_id": "mission_no_evidence",
                "goal": "No-op",
                "allowed_paths": ["modules/example.py"],
                "test_commands": [],
            },
            sandbox=FakeSandbox(),
        )

        self.assertFalse(result["ok"])
        self.assertEqual(
            result["error_code"],
            "hermes_coding_tool_evidence_incomplete",
        )

    def test_agent_rejects_test_evidence_without_returncode(self):
        class MissingReturncodeSandbox(FakeSandbox):
            def tool(
                self,
                mission_id,
                tool_name,
                arguments,
                timeout=300,
            ):
                if tool_name == "terminal.run":
                    return {
                        "ok": True,
                        "stdout": "claimed success",
                        "stderr": "",
                    }
                return super().tool(
                    mission_id,
                    tool_name,
                    arguments,
                    timeout=timeout,
                )

        def runner(mission, session):
            token = session["token"]
            broker = session["broker"]
            broker.execute(
                token,
                "coding_apply_edits",
                {
                    "edits": [{
                        "path": "modules/example.py",
                        "old": "VALUE = 1",
                        "new": "VALUE = 2",
                    }]
                },
            )
            broker.execute(
                token,
                "coding_run_tests",
                {"command_id": "focused"},
            )
            broker.execute(token, "coding_collect_diff", {})
            return {
                "ok": True,
                "summary": "没有真实退出码",
                "answer": "completed",
            }

        result = HermesCodingReleaseAgent(
            broker=CodingToolBroker(),
            runner=runner,
        ).run(
            {
                "mission_id": "mission_missing_returncode",
                "goal": "reject missing returncode",
                "allowed_paths": ["modules/example.py"],
                "test_commands": [{
                    "command_id": "focused",
                    "argv": ["python", "-m", "unittest"],
                }],
            },
            sandbox=MissingReturncodeSandbox(),
        )

        self.assertFalse(result["ok"])
        self.assertEqual(
            result["error_code"],
            "hermes_coding_tool_evidence_incomplete",
        )

    def test_agent_rejects_unregistered_test_even_with_prior_evidence(self):
        prior = [
            {
                "tool_name": "coding_apply_edits",
                "ok": True,
                "changed_paths": ["modules/example.py"],
            },
            {
                "tool_name": "coding_run_tests",
                "arguments": {"command_id": "focused"},
                "ok": True,
                "status": "passed",
                "returncode": 0,
                "expected_exit_codes": [0],
                "changed_paths": [],
            },
            {
                "tool_name": "coding_collect_diff",
                "ok": True,
                "changed_paths": ["modules/example.py"],
            },
        ]

        def runner(mission, session):
            token = session["token"]
            broker = session["broker"]
            broker.execute(
                token,
                "coding_run_tests",
                {"command_id": "focused"},
            )
            broker.execute(token, "coding_collect_diff", {})
            return {
                "ok": True,
                "summary": "没有登记测试",
                "answer": "completed",
            }

        result = HermesCodingReleaseAgent(
            broker=CodingToolBroker(),
            runner=runner,
        ).run(
            {
                "mission_id": "mission_unregistered_test",
                "goal": "reject unregistered tests",
                "allowed_paths": ["modules/example.py"],
                "test_commands": [],
            },
            prior_observations=prior,
            sandbox=self.sandbox,
        )

        self.assertFalse(result["ok"])
        self.assertEqual(
            result["error_code"],
            "hermes_coding_tool_evidence_incomplete",
        )


if __name__ == "__main__":
    unittest.main()
