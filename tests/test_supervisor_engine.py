from __future__ import annotations

import sys
import time
import unittest
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = ROOT / "agent-workspace"
if str(WORKSPACE) not in sys.path:
    sys.path.insert(0, str(WORKSPACE))

from harness.supervisor import models
from harness.supervisor.engine import SupervisorEngine


class SupervisorEngineTests(unittest.TestCase):
    def test_research_live_uses_task_specific_long_budget(self):
        with TemporaryDirectory() as temp:
            engine = SupervisorEngine(Path(temp))
            live = engine.create_run(
                "research_live_v1",
                "live-budget",
            )
            snapshot = engine.create_run(
                "research_v1",
                "snapshot-budget",
            )

            self.assertEqual(
                live.nodes[0].contract["budget"]["max_seconds"],
                1800,
            )
            self.assertEqual(
                snapshot.nodes[0].contract["budget"]["max_seconds"],
                60,
            )

    def test_late_success_result_is_not_discarded_as_timeout(self):
        class SlowSuccessRuntime:
            def run(self, agent_id, contract):
                now = datetime.now().astimezone().isoformat(
                    timespec="seconds"
                )
                yield {
                    "agent_id": agent_id,
                    "stage": "execute",
                    "current_step": "慢任务开始",
                    "progress_signature": "slow:start",
                    "heartbeat_at": now,
                    "last_progress_at": now,
                }
                time.sleep(1.05)
                finished = datetime.now().astimezone().isoformat(
                    timespec="seconds"
                )
                yield {
                    "agent_id": agent_id,
                    "stage": "completed",
                    "current_step": "慢任务完成",
                    "progress_signature": "completed",
                    "heartbeat_at": finished,
                    "last_progress_at": finished,
                    "result": {
                        "status": "succeeded",
                        "summary": "完成",
                        "artifact_type": "demo_result",
                        "artifact_content": {"ok": True},
                    },
                }

        with TemporaryDirectory() as temp:
            engine = SupervisorEngine(Path(temp))
            engine.fake_agents = SlowSuccessRuntime()
            run_id = "run_late_success"
            node = models.TaskNode(
                node_id="slow",
                parent_run_id=run_id,
                child_run_id="run_child_slow",
                agent_id="fake_agent",
                objective="验证迟完成",
                task_type="demo",
                contract={
                    "risk_class": "read_only",
                    "budget": {"max_seconds": 1},
                    "inputs": {},
                },
                workflow_phase="execute",
            )

            finished, decision, result = engine._execute_node(node)
            events = engine.store.events(run_id)

        self.assertIsNone(decision)
        self.assertEqual(finished.execution_status, "queued")
        self.assertEqual(result["status"], "succeeded")
        self.assertTrue(any(
            event.get("payload", {}).get("status") == "late_success"
            for event in events
        ))

    def test_success_run_completes_dag(self):
        with TemporaryDirectory() as temp:
            engine = SupervisorEngine(Path(temp))
            run = engine.create_run("success_v1", "success-1")
            result = engine.run_to_completion(run.run_id)
            snapshot = engine.snapshot(run.run_id)
            self.assertEqual(result.status, "succeeded")
            self.assertEqual(
                [node["node_id"] for node in snapshot["nodes"]],
                ["knowledge", "research", "verify"],
            )
            self.assertTrue(all(
                node["execution_status"] == "succeeded"
                for node in snapshot["nodes"]
            ))

    def test_dependent_node_waits_for_both_inputs(self):
        with TemporaryDirectory() as temp:
            engine = SupervisorEngine(Path(temp))
            run = engine.create_run("success_v1", "dag-1")
            engine.run_to_completion(run.run_id)
            events = engine.store.events(run.run_id)
            started = [
                event for event in events
                if event["kind"] == "node.started"
            ]
            verify_index = next(
                index for index, event in enumerate(started)
                if event["payload"]["node_id"] == "verify"
            )
            before = {
                event["payload"]["node_id"]
                for event in started[:verify_index]
            }
            self.assertTrue({"knowledge", "research"}.issubset(before))

    def test_idempotency_survives_engine_restart(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            first = SupervisorEngine(root).create_run("success_v1", "same-key")
            second = SupervisorEngine(root).create_run("success_v1", "same-key")
            self.assertEqual(first.run_id, second.run_id)

    def test_each_node_has_validated_task_contract(self):
        with TemporaryDirectory() as temp:
            engine = SupervisorEngine(Path(temp))
            run = engine.create_run("success_v1", "contract-1")
            node = engine.snapshot(run.run_id)["nodes"][0]
            self.assertEqual(
                node["contract"]["agent_id"],
                "fake_success_agent",
            )
            self.assertTrue(node["contract"]["acceptance_criteria"])

    def test_start_async_runs_to_terminal_state(self):
        with TemporaryDirectory() as temp:
            engine = SupervisorEngine(Path(temp))
            run = engine.create_run("success_v1", "async-1")
            thread = engine.start_async(run.run_id)
            thread.join(timeout=3)
            self.assertEqual(
                engine.snapshot(run.run_id)["status"],
                "succeeded",
            )

    def test_loop_scenario_pauses_at_repeat_three(self):
        with TemporaryDirectory() as temp:
            engine = SupervisorEngine(Path(temp))
            run = engine.create_run("loop_v1", "loop-1")
            result = engine.run_to_completion(run.run_id)
            snapshot = engine.snapshot(run.run_id)
            self.assertEqual(result.execution_status, "suspected_stuck")
            self.assertEqual(
                snapshot["nodes"][0]["execution_status"],
                "suspected_stuck",
            )
            self.assertTrue(any(
                event["kind"] == "monitor.suspected_stuck"
                for event in snapshot["events"]
            ))

    def test_permission_scenario_pauses_without_retry(self):
        with TemporaryDirectory() as temp:
            engine = SupervisorEngine(Path(temp))
            run = engine.create_run("permission_v1", "permission-1")
            result = engine.run_to_completion(run.run_id)
            self.assertEqual(result.execution_status, "paused")
            node = engine.snapshot(run.run_id)["nodes"][0]
            self.assertEqual(node["error_code"], "permission_denied")
            self.assertEqual(node["attempt"], 0)

    def test_cancel_parent_marks_queued_children_cancelled(self):
        with TemporaryDirectory() as temp:
            engine = SupervisorEngine(Path(temp))
            run = engine.create_run("success_v1", "cancel-1")
            engine.cancel(run.run_id)
            snapshot = engine.snapshot(run.run_id)
            self.assertEqual(snapshot["status"], "cancelled")
            self.assertTrue(all(
                node["execution_status"] == "cancelled"
                for node in snapshot["nodes"]
            ))

    def test_emergency_stop_blocks_new_runs(self):
        with TemporaryDirectory() as temp:
            engine = SupervisorEngine(Path(temp))
            engine.emergency_stop()
            with self.assertRaises(ValueError):
                engine.create_run("success_v1", "blocked-1")

    def test_retry_resets_paused_node_and_increments_attempt(self):
        with TemporaryDirectory() as temp:
            engine = SupervisorEngine(Path(temp))
            run = engine.create_run("loop_v1", "retry-1")
            engine.run_to_completion(run.run_id)
            engine.retry_node(run.run_id, "research_loop")
            node = engine.snapshot(run.run_id)["nodes"][0]
            self.assertEqual(node["attempt"], 1)

    def test_retry_respects_node_max_attempts(self):
        with TemporaryDirectory() as temp:
            engine = SupervisorEngine(Path(temp))
            run = engine.create_run("loop_v1", "retry-limit")
            engine.run_to_completion(run.run_id)
            engine.retry_node(run.run_id, "research_loop")
            with self.assertRaisesRegex(
                ValueError,
                "supervisor_retry_budget_exhausted",
            ):
                engine.retry_node(run.run_id, "research_loop")

    def test_two_read_only_nodes_can_start_before_verify(self):
        with TemporaryDirectory() as temp:
            engine = SupervisorEngine(Path(temp))
            run = engine.create_run("success_v1", "parallel-1")
            engine.run_to_completion(run.run_id)
            events = engine.store.events(run.run_id)
            first_two = [
                event["payload"]["node_id"]
                for event in events
                if event["kind"] == "node.started"
            ][:2]
            self.assertEqual(set(first_two), {"knowledge", "research"})

    def test_snapshot_contains_health_counts(self):
        with TemporaryDirectory() as temp:
            engine = SupervisorEngine(Path(temp))
            run = engine.create_run("success_v1", "snapshot-1")
            engine.run_to_completion(run.run_id)
            snapshot = engine.snapshot(run.run_id)
            self.assertEqual(snapshot["health"]["monitor"], "online")
            self.assertEqual(snapshot["health"]["running"], 0)
            self.assertEqual(snapshot["health"]["succeeded"], 3)

    def test_recover_stale_running_run(self):
        with TemporaryDirectory() as temp:
            engine = SupervisorEngine(Path(temp))
            run = engine.create_run("success_v1", "stale-run")
            node = replace(
                run.nodes[0],
                status="running",
                execution_status="running",
                updated_at="2000-01-01T00:00:00+08:00",
            )
            run = replace(
                run,
                status="running",
                execution_status="running",
                nodes=[node, *run.nodes[1:]],
                updated_at="2000-01-01T00:00:00+08:00",
            )
            engine.store.save_run(run)
            result = engine.recover_stale_runs(stale_after_seconds=0)
            snapshot = engine.snapshot(run.run_id)
            self.assertEqual(result["count"], 1)
            self.assertEqual(snapshot["status"], "paused")
            self.assertEqual(
                snapshot["nodes"][0]["execution_status"],
                "reconcile_required",
            )

    def test_recover_stale_does_not_convert_waiting_confirmation(self):
        with TemporaryDirectory() as temp:
            engine = SupervisorEngine(Path(temp))
            run = engine.create_run("success_v1", "waiting-confirmation")
            node = replace(
                run.nodes[0],
                status="waiting_confirmation",
                execution_status="waiting_confirmation",
                workflow_phase="execute",
                updated_at="2000-01-01T00:00:00+08:00",
            )
            run = replace(
                run,
                status="waiting_confirmation",
                execution_status="paused",
                nodes=[node, *run.nodes[1:]],
                updated_at="2000-01-01T00:00:00+08:00",
            )
            engine.store.save_run(run)

            result = engine.recover_stale_runs(stale_after_seconds=0)
            snapshot = engine.snapshot(run.run_id)

        self.assertEqual(result["count"], 0)
        self.assertEqual(snapshot["status"], "waiting_confirmation")
        self.assertEqual(
            snapshot["nodes"][0]["execution_status"],
            "waiting_confirmation",
        )

    def test_recover_stale_parent_with_paused_child(self):
        with TemporaryDirectory() as temp:
            engine = SupervisorEngine(Path(temp))
            run = engine.create_run("success_v1", "stale-paused-child")
            node = replace(
                run.nodes[0],
                status="paused",
                execution_status="paused",
                error_code="permission_denied",
                updated_at="2000-01-01T00:00:00+08:00",
            )
            run = replace(
                run,
                status="running",
                execution_status="paused",
                nodes=[node, *run.nodes[1:]],
                updated_at="2000-01-01T00:00:00+08:00",
            )
            engine.store.save_run(run)

            result = engine.recover_stale_runs(stale_after_seconds=0)
            snapshot = engine.snapshot(run.run_id)

        self.assertEqual(result["count"], 1)
        self.assertEqual(snapshot["status"], "paused")
        self.assertEqual(
            snapshot["execution_status"],
            "reconcile_required",
        )
        self.assertEqual(
            snapshot["nodes"][0]["execution_status"],
            "reconcile_required",
        )

    def test_paused_sibling_keeps_completed_parallel_result(self):
        scenario = {
            "scenario_id": "parallel_partial_v1",
            "goal": "parallel partial",
            "parent_capabilities": [
                {
                    "capability": "workspace.read",
                    "resource_scope": "*",
                },
            ],
            "parent_tools": ["fake.progress"],
            "nodes": [
                {
                    "node_id": "ok",
                    "agent_id": "fake_success_agent",
                    "objective": "完成分支",
                    "task_type": "demo_success",
                    "allowed_tools": ["fake.progress"],
                    "capabilities": [
                        {
                            "capability": "workspace.read",
                            "resource_scope": "*",
                        },
                    ],
                    "acceptance_criteria": ["完成"],
                },
                {
                    "node_id": "denied",
                    "agent_id": "fake_permission_agent",
                    "objective": "越权分支",
                    "task_type": "demo_permission",
                    "allowed_tools": ["fake.progress"],
                    "capabilities": [
                        {
                            "capability": "workspace.read",
                            "resource_scope": "*",
                        },
                    ],
                    "acceptance_criteria": ["拒绝"],
                },
            ],
        }

        class PartialRuntime:
            def run(self, agent_id, contract):
                now = __import__(
                    "datetime"
                ).datetime.now().astimezone().isoformat()
                if agent_id == "fake_permission_agent":
                    yield {
                        "agent_id": agent_id,
                        "permission_request": {
                            "capability": "ledger.write",
                        },
                        "heartbeat_at": now,
                        "last_progress_at": now,
                    }
                    return
                time.sleep(0.06)
                yield {
                    "agent_id": agent_id,
                    "progress_signature": "ok",
                    "heartbeat_at": now,
                    "last_progress_at": now,
                    "result": {
                        "status": "succeeded",
                        "summary": "完成",
                    },
                }

        with TemporaryDirectory() as temp:
            engine = SupervisorEngine(Path(temp))
            engine.fake_agents = PartialRuntime()
            with patch(
                "harness.supervisor.engine.demo.load_scenario",
                return_value=scenario,
            ):
                run = engine.create_run(
                    "parallel_partial_v1",
                    "parallel-partial",
                )
                result = engine.run_to_completion(run.run_id)
            snapshot = engine.snapshot(run.run_id)
            nodes = {
                item["node_id"]: item
                for item in snapshot["nodes"]
            }
            self.assertEqual(result.status, "paused")
            self.assertEqual(
                nodes["ok"]["execution_status"],
                "succeeded",
            )
            self.assertEqual(
                nodes["denied"]["execution_status"],
                "paused",
            )

    def test_read_only_nodes_actually_overlap(self):
        import threading
        import time

        class TrackingRuntime:
            def __init__(self):
                self.active = 0
                self.max_active = 0
                self.lock = threading.Lock()

            def run(self, agent_id, contract):
                with self.lock:
                    self.active += 1
                    self.max_active = max(self.max_active, self.active)
                try:
                    time.sleep(0.05)
                    now = __import__("datetime").datetime.now().astimezone().isoformat()
                    yield {
                        "agent_id": agent_id,
                        "stage": "demo",
                        "current_step": contract["objective"],
                        "progress_signature": contract["objective"],
                        "heartbeat_at": now,
                        "last_progress_at": now,
                        "result": {
                            "status": "succeeded",
                            "summary": contract["objective"],
                        },
                    }
                finally:
                    with self.lock:
                        self.active -= 1

        with TemporaryDirectory() as temp:
            engine = SupervisorEngine(Path(temp))
            tracker = TrackingRuntime()
            engine.fake_agents = tracker
            run = engine.create_run("success_v1", "overlap-1")
            engine.run_to_completion(run.run_id)
            self.assertGreaterEqual(tracker.max_active, 2)

    def test_operations_agent_publishes_summary_artifact(self):
        snapshot = {
            "workspace": {
                "tradeDate": "2026-11-21",
                "stocks": {
                    "positions": [],
                    "candidates": [],
                    "events": [],
                },
                "etfs": {"items": []},
                "operations": {
                    "deliveryCounts": {},
                    "wechat": {"status": "ready"},
                    "errors": [],
                },
            },
            "databases": {
                "summary": {"databaseCount": 4, "issueCount": 0},
                "warnings": [],
            },
        }
        with TemporaryDirectory() as temp:
            engine = SupervisorEngine(
                Path(temp),
                operations_reader=lambda: snapshot,
            )
            run = engine.create_run("operations_v1", "operations-1")
            result = engine.run_to_completion(run.run_id)
            node = engine.snapshot(run.run_id)["nodes"][0]
            self.assertEqual(result.status, "succeeded")
            self.assertIn("数据库4个", node["result"]["summary"])
            self.assertEqual(
                node["result"]["artifact"]["artifact_type"],
                "operations_snapshot",
            )

    def test_research_agent_writes_sandbox_and_artifact(self):
        snapshot = {
            "knowledge": {
                "videos": 222,
                "transcript_segments": 25227,
                "predictions": 433,
                "outcomes": 341,
                "latest_videos": [],
            },
            "ladder": {
                "trade_date": "2026-11-19",
                "market": {"phase": "冰点", "max_height": 3},
                "branches": [],
            },
        }
        with TemporaryDirectory() as temp:
            engine = SupervisorEngine(
                Path(temp),
                research_reader=lambda: snapshot,
            )
            run = engine.create_run("research_v1", "research-1")
            result = engine.run_to_completion(run.run_id)
            node = engine.snapshot(run.run_id)["nodes"][0]
            self.assertEqual(result.status, "succeeded")
            self.assertIn("视频222个", node["result"]["summary"])
            self.assertEqual(
                node["result"]["artifact"]["artifact_type"],
                "research_candidate",
            )
            self.assertTrue(
                (Path(temp) / "research_sandbox.db").exists()
            )

    def test_research_batch_agent_uses_batch_runtime(self):
        batch = {
            "batch_id": "batch_demo",
            "videos": [
                {
                    "video_id": "v1",
                    "title": "视频1",
                    "author": "作者1",
                    "published_at": "2026-11-19 16:00:00",
                    "evidence_level": "transcript",
                    "transcript_segment_count": 3,
                    "focus_stocks": [],
                    "questions": [],
                    "errors": [],
                    "content_sha256": "a" * 64,
                }
            ],
        }
        with TemporaryDirectory() as temp:
            engine = SupervisorEngine(
                Path(temp),
                research_batch_reader=lambda: batch,
            )
            run = engine.create_run("research_batch_v1", "batch-1")
            result = engine.run_to_completion(run.run_id)
            node = engine.snapshot(run.run_id)["nodes"][0]
            self.assertEqual(result.status, "succeeded")
            self.assertEqual(
                node["result"]["artifact"]["artifact_type"],
                "research_batch_candidate",
            )

    def test_research_live_agent_uses_confirmed_inputs(self):
        batch = {
            "batch_id": "batch_live",
            "videos": [
                {
                    "video_id": "v1",
                    "title": "视频1",
                    "author": "作者1",
                    "published_at": "2026-11-21 20:00:00",
                    "evidence_level": "transcript",
                    "transcript_segment_count": 3,
                    "focus_stocks": [],
                    "questions": [],
                    "errors": [],
                    "content_sha256": "a" * 64,
                }
            ],
        }

        class FakeService:
            def extract(self, urls, output_dir, ocr=False):
                self.urls = urls
                self.output_dir = output_dir
                self.ocr = ocr
                return batch

        class FakeIngestService:
            def __init__(self):
                self.calls = []

            def ingest_directory(self, batch_dir):
                self.calls.append(Path(batch_dir))
                return {
                    "ok": True,
                    "batch_id": "batch_live",
                    "video_files": ["video_v1.json"],
                    "ingested_count": 1,
                    "error_count": 0,
                }

        ingest_service = FakeIngestService()
        with TemporaryDirectory() as temp:
            engine = SupervisorEngine(
                Path(temp),
                douyin_service=FakeService(),
                research_ingest_service=ingest_service,
            )
            run = engine.create_run(
                "research_live_v1",
                "live-1",
                inputs={
                    "urls": ["https://v.douyin.com/example/"],
                    "output_dir": str(Path(temp) / "batch_live"),
                    "confirmed": True,
                    "ocr": False,
                },
            )
            result = engine.run_to_completion(run.run_id)
            nodes = engine.snapshot(run.run_id)["nodes"]
            self.assertEqual(result.status, "succeeded")
            self.assertEqual(
                nodes[0]["result"]["artifact"]["artifact_type"],
                "research_live_candidate",
            )
            self.assertEqual(
                nodes[1]["result"]["artifact"]["artifact_type"],
                "research_ingest_result",
            )
            self.assertEqual(
                ingest_service.calls,
                [Path(temp) / "batch_live"],
            )

    def test_unconfirmed_live_run_waits_for_confirmation(self):
        calls = []

        class BlockingService:
            def extract(self, urls, output_dir, ocr=False):
                calls.append((urls, output_dir, ocr))
                raise AssertionError("未确认任务不得执行提取")

        with TemporaryDirectory() as temp:
            engine = SupervisorEngine(
                Path(temp),
                douyin_service=BlockingService(),
                security_mode="shadow",
            )
            run = engine.create_run(
                "research_live_v1",
                "live-unconfirmed-status",
                inputs={
                    "urls": ["https://v.douyin.com/example/"],
                    "output_dir": str(
                        Path(temp)
                        / "research"
                        / "inbox"
                        / "batch_live_unconfirmed"
                    ),
                    "confirmed": False,
                    "ocr": False,
                },
            )
            result = engine.run_to_completion(run.run_id)
            self.assertEqual(result.status, "waiting_confirmation")
            self.assertEqual(result.execution_status, "paused")
            self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
