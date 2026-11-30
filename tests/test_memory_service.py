from __future__ import annotations

import importlib
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = ROOT / "agent-workspace"
if str(WORKSPACE) not in sys.path:
    sys.path.insert(0, str(WORKSPACE))


def memory_service_class():
    try:
        module = importlib.import_module("harness.memory.service")
    except ModuleNotFoundError as exc:
        raise AssertionError("MemoryService 尚未实现") from exc
    return module.MemoryService


class Clock:
    def __init__(self, value):
        self.value = value

    def __call__(self):
        return self.value

    def advance(self, seconds):
        self.value = self.value + timedelta(seconds=seconds)


class MemoryServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.clock = Clock(
            datetime(2026, 11, 24, 8, 0, tzinfo=timezone.utc)
        )
        service_class = memory_service_class()
        self.service = service_class(
            self.root / "memory.db",
            action_ttl_seconds=900,
            clock=self.clock,
        )

    def tearDown(self):
        self.temp.cleanup()

    def test_dispatch_rejects_unknown_command(self):
        result = self.service.dispatch(
            "memory_delete_everything",
            {},
        )
        self.assertFalse(result["ok"])
        self.assertEqual(
            result["error"]["code"],
            "memory_command_forbidden",
        )

    def test_dispatch_write_and_read_episode(self):
        written = self.service.dispatch(
            "memory_write_episode",
            {
                "scope": "main",
                "session_id": "session-1",
                "conversation_id": "conv-1",
                "kind": "message",
                "content": "记忆写入测试",
                "source_refs": ["message:m1"],
                "idempotency_key": "service-episode-1",
            },
        )
        self.assertTrue(written["ok"], written)
        episode_id = written["data"]["episode_id"]
        read = self.service.dispatch(
            "memory_get_episode",
            {
                "scope": "main",
                "episode_id": episode_id,
            },
        )
        self.assertTrue(read["ok"], read)
        self.assertEqual(read["data"]["content"], "记忆写入测试")

    def test_context_contains_working_state_and_provenance(self):
        self.service.dispatch(
            "memory_update_working_state",
            {
                "scope": "main",
                "session_id": "session-context",
                "conversation_id": "conv-context",
                "task_id": "task-context",
                "status": "running",
                "checkpoint": {
                    "phase": "retrieve",
                    "next": "generate",
                },
            },
        )
        self.service.dispatch(
            "memory_write_episode",
            {
                "scope": "main",
                "session_id": "session-context",
                "conversation_id": "conv-context",
                "kind": "decision",
                "summary": "记忆检索",
                "content": "GraphRAG 需要返回来源和时间",
                "source_refs": ["design:memory"],
                "idempotency_key": "context-episode",
            },
        )
        result = self.service.dispatch(
            "memory_get_context",
            {
                "scope": "main",
                "session_id": "session-context",
                "conversation_id": "conv-context",
                "query": "GraphRAG",
            },
        )
        self.assertTrue(result["ok"], result)
        data = result["data"]
        self.assertEqual(
            data["working_state"]["checkpoint"]["next"],
            "generate",
        )
        self.assertTrue(data["episodes"])
        self.assertEqual(
            data["episodes"][0]["source_refs"],
            ["design:memory"],
        )
        self.assertEqual(data["memory_status"]["status"], "ok")
        self.assertTrue(data["source_refs"])
        self.assertTrue(all(
            isinstance(item, str)
            for item in data["source_refs"]
        ))
        self.assertLessEqual(
            data["budget"]["chars"],
            data["budget"]["max_chars"],
        )

    def test_candidate_promotion_requires_exact_confirmation(self):
        candidate_result = self.service.dispatch(
            "memory_upsert_structured_candidate",
            {
                "scope": "main",
                "subject_name": "用户",
                "subject_type": "person",
                "predicate": "偏好",
                "object_value": "先给结论",
                "source_refs": ["episode:preference"],
                "confidence": 0.9,
            },
        )
        fact_id = candidate_result["data"]["fact_id"]
        preview = self.service.dispatch(
            "memory_promote_candidate",
            {
                "scope": "main",
                "fact_id": fact_id,
            },
        )
        self.assertTrue(preview["ok"], preview)
        self.assertEqual(
            preview["data"]["status"],
            "awaiting_confirmation",
        )
        action_id = preview["data"]["action_id"]
        active_before = self.service.store.list_facts(
            scope="main",
            statuses=["active"],
        )
        self.assertEqual(active_before, [])

        with self.assertRaisesRegex(
            ValueError,
            "confirmation_mismatch",
        ):
            self.service.confirm_action(
                action_id,
                "确认",
            )
        active_still_empty = self.service.store.list_facts(
            scope="main",
            statuses=["active"],
        )
        self.assertEqual(active_still_empty, [])

        confirmed = self.service.confirm_action(
            action_id,
            f"确认 #{action_id}",
        )
        self.assertEqual(confirmed["status"], "active")
        active_after = self.service.store.list_facts(
            scope="main",
            statuses=["active"],
        )
        self.assertEqual(len(active_after), 1)
        self.assertEqual(active_after[0]["fact_id"], fact_id)

        with self.assertRaisesRegex(ValueError, "action_consumed"):
            self.service.confirm_action(
                action_id,
                f"确认 #{action_id}",
            )

    def test_expired_promotion_action_cannot_activate(self):
        candidate = self.service.store.upsert_structured_candidate(
            scope="main",
            subject_name="项目",
            subject_type="project",
            predicate="目标",
            object_value="可恢复",
            source_refs=["design:recovery"],
        )
        preview = self.service.dispatch(
            "memory_promote_candidate",
            {
                "scope": "main",
                "fact_id": candidate["fact_id"],
            },
        )
        action_id = preview["data"]["action_id"]
        self.clock.advance(901)
        with self.assertRaisesRegex(ValueError, "action_expired"):
            self.service.confirm_action(
                action_id,
                f"确认 #{action_id}",
            )
        self.assertEqual(
            self.service.store.list_facts(
                scope="main",
                statuses=["active"],
            ),
            [],
        )

    def test_cross_scope_promotion_is_rejected(self):
        candidate = self.service.store.upsert_structured_candidate(
            scope="main",
            subject_name="项目",
            subject_type="project",
            predicate="约束",
            object_value="禁止越权",
            source_refs=["design:scope"],
        )
        result = self.service.dispatch(
            "memory_promote_candidate",
            {
                "scope": "research",
                "fact_id": candidate["fact_id"],
            },
        )
        self.assertFalse(result["ok"])
        self.assertEqual(
            result["error"]["code"],
            "fact_not_found",
        )

    def test_context_budget_trims_sources_with_episode(self):
        self.service.dispatch(
            "memory_update_working_state",
            {
                "scope": "main",
                "session_id": "session-budget",
                "conversation_id": "conv-budget",
                "status": "running",
                "checkpoint": {"phase": "budget"},
            },
        )
        self.service.dispatch(
            "memory_write_episode",
            {
                "scope": "main",
                "session_id": "session-budget",
                "conversation_id": "conv-budget",
                "kind": "message",
                "summary": "长上下文",
                "content": "预算测试" * 300,
                "source_refs": ["episode:long-budget"],
                "idempotency_key": "long-budget",
            },
        )
        result = self.service.dispatch(
            "memory_get_context",
            {
                "scope": "main",
                "session_id": "session-budget",
                "conversation_id": "conv-budget",
                "query": "预算测试",
                "episode_limit": 1,
                "max_chars": 1000,
            },
        )
        self.assertTrue(result["ok"], result)
        data = result["data"]
        self.assertLessEqual(data["budget"]["chars"], 1000)
        self.assertNotIn(
            "episode:long-budget",
            data["source_refs"],
        )


if __name__ == "__main__":
    unittest.main()
