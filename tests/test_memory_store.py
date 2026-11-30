from __future__ import annotations

import importlib
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = ROOT / "agent-workspace"
if str(WORKSPACE) not in sys.path:
    sys.path.insert(0, str(WORKSPACE))


def memory_store_class():
    try:
        module = importlib.import_module("harness.memory.store")
    except ModuleNotFoundError as exc:
        raise AssertionError("MemoryStore 尚未实现") from exc
    return module.MemoryStore


class MemoryStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.db_path = self.root / "workspace-data" / "memory.db"
        store_class = memory_store_class()
        self.store = store_class(self.db_path)

    def tearDown(self):
        self.temp.cleanup()

    def test_database_is_independent_and_schema_is_created(self):
        health = self.store.health()
        self.assertTrue(self.db_path.exists())
        self.assertNotEqual(self.db_path.name, "data_store.db")
        self.assertNotEqual(self.db_path.name, "knowledge.db")
        self.assertEqual(health["schema_version"], 1)
        self.assertEqual(health["integrity"], "ok")
        self.assertEqual(health["quick_check"], "ok")
        self.assertTrue(health["fts5"])
        self.assertEqual(health["counts"]["episodes"], 0)

        with closing(sqlite3.connect(self.db_path)) as connection:
            tables = {
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master "
                    "WHERE type IN ('table','view')"
                )
            }
        self.assertIn("working_states", tables)
        self.assertIn("episodes", tables)
        self.assertIn("episode_fts", tables)
        self.assertIn("facts", tables)
        self.assertIn("entity_relations", tables)
        self.assertIn("memory_actions", tables)

    def test_episode_write_is_idempotent_and_redacts_secret(self):
        first = self.store.write_episode(
            scope="main",
            session_id="session-1",
            conversation_id="conv-1",
            kind="message",
            role="user",
            summary="令牌测试",
            content=(
                "api_key=abc123456789 "  # gitleaks:allow - synthetic redaction test
                "Authorization: Bearer top-secret-token "
                "密码=不能入库"
            ),
            source_refs=["conversation:conv-1", "message:m1"],
            idempotency_key="episode-idem-1",
        )
        second = self.store.write_episode(
            scope="main",
            session_id="session-1",
            conversation_id="conv-1",
            kind="message",
            role="user",
            summary="令牌测试",
            content=(
                "api_key=abc123456789 "  # gitleaks:allow - synthetic redaction test
                "Authorization: Bearer top-secret-token "
                "密码=不能入库"
            ),
            source_refs=["conversation:conv-1", "message:m1"],
            idempotency_key="episode-idem-1",
        )

        self.assertEqual(first["episode_id"], second["episode_id"])
        self.assertFalse(first["deduplicated"])
        self.assertTrue(second["deduplicated"])
        saved = self.store.get_episode(first["episode_id"])
        self.assertNotIn("abc123456789", saved["content"])
        self.assertNotIn("top-secret-token", saved["content"])
        self.assertEqual(saved["source_refs"], [
            "conversation:conv-1",
            "message:m1",
        ])
        self.assertEqual(saved["trust_level"], "system_derived")
        self.assertEqual(saved["retention_status"], "active")
        self.assertTrue(saved["redacted"])

    def test_search_is_scope_filtered_and_returns_provenance(self):
        self.store.write_episode(
            scope="main",
            session_id="session-main",
            kind="decision",
            summary="记忆检索方案",
            content="采用 SQLite 与 GraphRAG 做本机记忆检索",
            source_refs=["design:memory-v1"],
            idempotency_key="search-main",
        )
        self.store.write_episode(
            scope="research",
            session_id="session-research",
            kind="decision",
            summary="研究检索方案",
            content="GraphRAG 仅用于研究证据",
            source_refs=["design:research"],
            idempotency_key="search-research",
        )

        result = self.store.search(
            scope="main",
            query="GraphRAG",
            limit=10,
        )
        self.assertEqual(len(result["episodes"]), 1)
        episode = result["episodes"][0]
        self.assertEqual(episode["scope"], "main")
        self.assertEqual(episode["source_refs"], ["design:memory-v1"])
        self.assertIn(episode["trust_level"], {
            "system_derived",
            "user_provided",
            "verified",
        })
        self.assertGreaterEqual(episode["score"], 0)

    def test_chinese_query_falls_back_when_fts_tokenization_misses(self):
        self.store.write_episode(
            scope="main",
            session_id="session-cn",
            kind="message",
            content="跨会话恢复需要保留检查点和下一步动作",
            source_refs=["test:cn"],
            idempotency_key="cn-query",
        )
        result = self.store.search(
            scope="main",
            query="跨会话恢复",
            limit=10,
        )
        self.assertEqual(len(result["episodes"]), 1)
        self.assertEqual(
            result["episodes"][0]["source_refs"],
            ["test:cn"],
        )

    def test_time_filters_normalize_timezone_offsets(self):
        self.store.write_episode(
            scope="main",
            session_id="session-time",
            kind="message",
            content="本地零点事件",
            event_at="2026-11-24T08:00:00+08:00",
            source_refs=["test:time-local"],
            idempotency_key="time-local",
        )
        self.store.write_episode(
            scope="main",
            session_id="session-time",
            kind="message",
            content="UTC两点事件",
            event_at="2026-11-24T02:00:00+00:00",
            source_refs=["test:time-utc"],
            idempotency_key="time-utc",
        )
        result = self.store.search(
            scope="main",
            query="事件",
            since="2026-11-24T01:00:00+00:00",
        )
        self.assertEqual(len(result["episodes"]), 1)
        self.assertEqual(
            result["episodes"][0]["source_refs"],
            ["test:time-utc"],
        )

    def test_candidate_fact_never_appears_as_active(self):
        candidate = self.store.upsert_structured_candidate(
            scope="main",
            subject_name="用户",
            subject_type="person",
            predicate="偏好",
            object_value="先给结论再给证据",
            source_refs=["episode:preference-1"],
            confidence=0.8,
        )
        self.assertEqual(candidate["status"], "candidate")
        self.assertEqual(candidate["trust_level"], "model_generated")

        active = self.store.list_facts(
            scope="main",
            statuses=["active"],
        )
        pending = self.store.list_facts(
            scope="main",
            statuses=["candidate"],
        )
        self.assertEqual(active, [])
        self.assertEqual(len(pending), 1)
        self.assertEqual(
            pending[0]["source_refs"],
            ["episode:preference-1"],
        )

    def test_candidate_requires_source_reference(self):
        with self.assertRaisesRegex(ValueError, "source_refs_required"):
            self.store.upsert_structured_candidate(
                scope="main",
                subject_name="用户",
                subject_type="person",
                predicate="偏好",
                object_value="无来源推断",
                source_refs=[],
            )

    def test_structured_candidate_redacts_entity_and_value(self):
        self.store.upsert_structured_candidate(
            scope="main",
            subject_name="api_key=subject-secret",
            subject_type="topic",
            predicate="令牌=predicate-secret",
            object_value="password=object-secret",
            source_refs=["test:structured-redaction"],
        )
        facts = self.store.list_facts(
            scope="main",
            statuses=["candidate"],
        )
        self.assertEqual(len(facts), 1)
        serialized = str(facts[0])
        self.assertNotIn("subject-secret", serialized)
        self.assertNotIn("predicate-secret", serialized)
        self.assertNotIn("object-secret", serialized)

    def test_fact_search_uses_bm25_and_preserves_candidate_status(self):
        self.store.upsert_structured_candidate(
            scope="main",
            subject_name="记忆系统",
            subject_type="project",
            predicate="检索方式",
            object_value="GraphRAG 图扩展",
            object_type="topic",
            object_entity_name="GraphRAG",
            source_refs=["design:fact-search"],
        )
        result = self.store.search(
            scope="main",
            query="GraphRAG",
            limit=10,
        )
        self.assertEqual(len(result["facts"]), 1)
        fact = result["facts"][0]
        self.assertEqual(fact["status"], "candidate")
        self.assertEqual(fact["match_reason"], "bm25")
        self.assertGreaterEqual(fact["score"], 0)
        self.assertEqual(
            fact["source_refs"],
            ["design:fact-search"],
        )
        self.assertTrue(result["graph"]["nodes"])
        self.assertTrue(result["graph"]["edges"])

    def test_graph_neighborhood_is_bounded_and_source_backed(self):
        first = self.store.upsert_structured_candidate(
            scope="main",
            subject_name="记忆系统",
            subject_type="project",
            predicate="使用",
            object_value="GraphRAG",
            object_type="topic",
            source_refs=["design:graph"],
        )
        self.store.link_entities(
            scope="main",
            from_entity_id=first["subject_entity_id"],
            relation_type="depends_on",
            to_entity_id=first["object_entity_id"],
            source_refs=["design:graph"],
        )
        graph = self.store.graph_neighborhood(
            scope="main",
            entity_id=first["subject_entity_id"],
            max_hops=2,
            max_nodes=20,
            max_edges=30,
        )
        self.assertLessEqual(len(graph["nodes"]), 20)
        self.assertLessEqual(len(graph["edges"]), 30)
        self.assertTrue(graph["nodes"])
        self.assertTrue(graph["edges"])
        self.assertTrue(all(node["source_refs"] for node in graph["nodes"]))
        self.assertTrue(all(edge["source_refs"] for edge in graph["edges"]))

    def test_recover_session_returns_checkpoint_and_open_task(self):
        self.store.write_episode(
            scope="main",
            session_id="session-recover",
            conversation_id="conv-recover",
            task_id="task-recover",
            run_id="run-recover",
            kind="checkpoint",
            content="已进入验证阶段",
            source_refs=["run:run-recover"],
            idempotency_key="recover-episode",
        )
        state = self.store.update_working_state(
            scope="main",
            session_id="session-recover",
            conversation_id="conv-recover",
            task_id="task-recover",
            run_id="run-recover",
            status="running",
            checkpoint={
                "phase": "verify",
                "next": "run_memory_tests",
            },
            pending_action={
                "action_id": "act-1",
                "summary": "等待确认",
            },
        )
        self.assertEqual(state["version"], 1)

        recovered = self.store.recover_session(
            scope="main",
            session_id="session-recover",
            conversation_id="conv-recover",
        )
        self.assertTrue(recovered["recovered"])
        self.assertEqual(
            recovered["working_state"]["checkpoint"]["next"],
            "run_memory_tests",
        )
        self.assertEqual(
            recovered["working_state"]["pending_action"]["action_id"],
            "act-1",
        )
        self.assertEqual(
            recovered["recent_episodes"][0]["kind"],
            "checkpoint",
        )

    def test_working_state_version_conflict_does_not_overwrite(self):
        self.store.update_working_state(
            scope="main",
            session_id="session-version",
            task_id="task-version",
            status="running",
            checkpoint={"phase": "plan"},
        )
        with self.assertRaisesRegex(
            ValueError,
            "working_state_conflict",
        ):
            self.store.update_working_state(
                scope="main",
                session_id="session-version",
                task_id="task-version",
                status="running",
                checkpoint={"phase": "execute"},
                expected_version=0,
            )
        recovered = self.store.recover_session(
            scope="main",
            session_id="session-version",
        )
        self.assertEqual(
            recovered["working_state"]["checkpoint"]["phase"],
            "plan",
        )

    def test_forget_request_suppresses_without_physical_delete(self):
        episode = self.store.write_episode(
            scope="main",
            session_id="session-forget",
            kind="message",
            content="需要遗忘但保留审计",
            source_refs=["test:forget"],
            idempotency_key="forget-episode",
        )
        result = self.store.request_forget(
            scope="main",
            target_type="episode",
            target_id=episode["episode_id"],
            reason="用户要求停止使用",
        )
        self.assertEqual(result["status"], "requested")
        saved = self.store.get_episode(episode["episode_id"])
        self.assertEqual(saved["retention_status"], "suppressed")
        search = self.store.search(
            scope="main",
            query="遗忘",
            limit=10,
        )
        self.assertEqual(search["episodes"], [])

    def test_metrics_return_null_before_any_recovery_samples(self):
        metrics = self.store.metrics()
        self.assertIsNone(metrics["recovery_success_rate"])
        self.assertIsNone(metrics["checkpoint_restore_success_rate"])
        self.assertEqual(metrics["sensitive_redacted_total"], 0)
        self.assertEqual(metrics["deduplicated_total"], 0)
        self.assertEqual(metrics["source_refs_missing_total"], 0)
        self.assertEqual(
            metrics["candidate_promotion_confirmed_total"],
            0,
        )
        self.assertEqual(metrics["counts"]["episodes"], 0)


if __name__ == "__main__":
    unittest.main()
