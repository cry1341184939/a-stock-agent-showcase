from __future__ import annotations

import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = ROOT / "agent-workspace"
if str(WORKSPACE) not in sys.path:
    sys.path.insert(0, str(WORKSPACE))

from harness.supervisor.agentic_rag import (
    AgenticRagController,
    EvidenceSufficiencyChecker,
    RetrievalBudget,
    RetrievalGateway,
    RetrievalHit,
    RetrievalQuery,
    QueryRewriter,
    ResearchEvidenceRetriever,
    MemoryEvidenceRetriever,
)


class FakeRetriever:
    def __init__(self, rows):
        self.rows = list(rows)
        self.calls = []

    def search(self, query, limit=10, **kwargs):
        self.calls.append({
            "query": query,
            "limit": limit,
            **dict(kwargs),
        })
        return self.rows[:limit]


def hit(
    evidence_id,
    source="research",
    trust_level="external_verified",
    age_days=0,
    content="证据",
):
    event_at = (
        datetime.now().astimezone() - timedelta(days=age_days)
    ).isoformat(timespec="seconds")
    return RetrievalHit(
        evidence_id=evidence_id,
        source=source,
        content=content,
        score=1.0,
        trust_level=trust_level,
        event_at=event_at,
        observed_at=event_at,
        source_ref="source:" + evidence_id,
    )


class QueryRewriterTests(unittest.TestCase):
    def test_rewrite_preserves_entities_date_scope_and_negation(self):
        rewritten = QueryRewriter().rewrite(
            "看下2026-11-24 阳光 不是 东方 的连板判断",
            entities=("阳光照明", "东方海洋"),
            scope="research:leader",
        )
        self.assertTrue(rewritten["preserved_entities"])
        self.assertIn("2026-11-24", rewritten["time_filters"])
        self.assertIn("不是", rewritten["negations"])
        self.assertEqual(rewritten["scope"], "research:leader")
        self.assertEqual(rewritten["network_access"], False)


class RetrievalGatewayTests(unittest.TestCase):
    def test_gateway_enforces_budget_and_deduplicates_calls(self):
        retriever = FakeRetriever([
            hit("ev_1"),
            hit("ev_2"),
        ])
        gateway = RetrievalGateway(
            {"research": retriever},
            budget=RetrievalBudget(
                max_calls=2,
                max_hits=10,
                max_graph_hops=2,
                max_chars=12000,
            ),
        )
        query = RetrievalQuery(
            query="阳光照明 2026-11-24",
            sources=("research",),
            scope="research:leader",
        )
        first = gateway.retrieve(query)
        duplicate = gateway.retrieve(query)
        gateway.retrieve(RetrievalQuery(
            query="东方海洋",
            sources=("research",),
            scope="research:leader",
        ))
        blocked = gateway.retrieve(RetrievalQuery(
            query="第三个查询",
            sources=("research",),
            scope="research:leader",
        ))

        self.assertEqual(len(first["hits"]), 2)
        self.assertTrue(duplicate["duplicate_blocked"])
        self.assertEqual(len(retriever.calls), 2)
        self.assertTrue(blocked["budget_exhausted"])

    def test_unknown_source_fails_closed(self):
        gateway = RetrievalGateway({})
        result = gateway.retrieve(RetrievalQuery(
            query="持仓",
            sources=("unknown_source",),
        ))
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_code"], "source_not_registered")
        self.assertEqual(result["hits"], [])


class EvidenceSufficiencyTests(unittest.TestCase):
    def test_fresh_cross_source_evidence_is_sufficient(self):
        result = EvidenceSufficiencyChecker().evaluate(
            [
                hit("ev_1", source="research"),
                hit(
                    "ev_2",
                    source="memory",
                    trust_level="internal_derived",
                ),
            ],
            required_sources=("research", "memory"),
            max_age_days=7,
        )
        self.assertTrue(result["sufficient"])
        self.assertEqual(result["answer_level"], "evidence_grounded")

    def test_stale_or_conflicting_evidence_requires_reconcile(self):
        result = EvidenceSufficiencyChecker().evaluate(
            [
                hit("ev_1", age_days=30),
                RetrievalHit(
                    evidence_id="ev_2",
                    source="research",
                    content="相反结论",
                    score=0.8,
                    trust_level="external_verified",
                    event_at=datetime.now().astimezone().isoformat(),
                    observed_at=datetime.now().astimezone().isoformat(),
                    source_ref="source:ev_2",
                    conflicts_with=("ev_1",),
                ),
            ],
            required_sources=("research",),
            max_age_days=7,
        )
        self.assertFalse(result["sufficient"])
        self.assertEqual(result["answer_level"], "clarify_or_reconcile")
        self.assertIn("stale_evidence", result["missing_fields"])
        self.assertEqual(result["conflicts"][0]["evidence_id"], "ev_2")


class AgenticRagControllerTests(unittest.TestCase):
    def test_controller_retrieves_then_stops_when_evidence_is_sufficient(self):
        retriever = FakeRetriever([
            hit("ev_1", source="research"),
        ])
        gateway = RetrievalGateway(
            {"research": retriever},
            budget=RetrievalBudget(
                max_calls=3,
                max_hits=10,
                max_graph_hops=2,
                max_chars=12000,
            ),
        )
        steps = iter([
            {
                "decision": "retrieve",
                "queries": [{
                    "source": "research",
                    "query": "阳光照明 2026-11-24",
                }],
            },
            {"decision": "stop"},
        ])
        seen = []

        def planner(state):
            seen.append(state)
            return next(steps)

        controller = AgenticRagController(
            gateway,
            EvidenceSufficiencyChecker(),
        )
        result = controller.run(
            goal="总结阳光照明研究证据",
            required_sources=("research",),
            planner=planner,
            max_age_days=7,
        )

        self.assertTrue(result["ok"], result)
        self.assertEqual(result["stop_reason"], "sufficient_evidence")
        self.assertEqual(len(result["pack"]["hits"]), 1)
        self.assertEqual(result["retrieval_calls"], 1)
        self.assertFalse(seen[1]["sufficiency"]["sufficient"] is False)

    def test_duplicate_queries_stop_as_no_progress(self):
        retriever = FakeRetriever([])
        gateway = RetrievalGateway(
            {"research": retriever},
            budget=RetrievalBudget(
                max_calls=3,
                max_hits=10,
                max_graph_hops=2,
                max_chars=12000,
            ),
        )
        response = {
            "decision": "retrieve",
            "queries": [{
                "source": "research",
                "query": "没有证据的问题",
            }],
        }
        controller = AgenticRagController(
            gateway,
            EvidenceSufficiencyChecker(),
        )
        result = controller.run(
            goal="无证据问题",
            required_sources=("research",),
            planner=lambda state: response,
            max_age_days=7,
        )
        self.assertFalse(result["ok"])
        self.assertEqual(result["stop_reason"], "no_progress")


class ResearchEvidenceRetrieverTests(unittest.TestCase):
    def test_research_adapter_normalizes_existing_search_results(self):
        retriever = ResearchEvidenceRetriever(
            lambda query, limit: [{
                "video_id": "video_1",
                "segment_index": 3,
                "start_seconds": 12,
                "text": "阳光照明属于观察分支",
                "title": "复盘",
                "author": "作者",
                "published_at": "2026-11-24T10:00:00+08:00",
            }]
        )
        hits = retriever.search("阳光照明", limit=3)
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0].source, "research")
        self.assertEqual(hits[0].trust_level, "external_verified")
        self.assertIn("video_1", hits[0].source_ref)

    def test_memory_adapter_preserves_facts_and_graph_as_candidate_evidence(self):
        class Adapter:
            def search(self, **kwargs):
                return {
                    "episodes": [],
                    "facts": [{
                        "fact_id": "fact_1",
                        "subject_name": "阳光照明",
                        "predicate": "属于",
                        "object_value": "观察分支",
                        "trust_level": "internal_derived",
                        "recorded_at": "2026-11-24T10:00:00+08:00",
                    }],
                    "graph": {
                        "nodes": [{
                            "entity_id": "ent_1",
                            "canonical_name": "阳光照明",
                        }],
                        "edges": [{
                            "edge_id": "edge_1",
                            "predicate": "属于",
                        }],
                        "truncated": False,
                    },
                }

        hits = MemoryEvidenceRetriever(
            Adapter(),
            scope="main",
        ).search("阳光照明", limit=5)

        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0].evidence_id, "fact_1")
        self.assertIn("阳光照明", hits[0].content)
        self.assertEqual(
            hits[0].metadata["graph"]["edges"][0]["edge_id"],
            "edge_1",
        )


if __name__ == "__main__":
    unittest.main()
