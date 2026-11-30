from __future__ import annotations

from .contracts import RetrievalHit


class ResearchEvidenceRetriever:
    source = "research"

    def __init__(self, search_fn):
        if not callable(search_fn):
            raise TypeError("research_search_function_required")
        self.search_fn = search_fn

    def search(self, query, limit=10, **kwargs):
        rows = self.search_fn(str(query), limit=int(limit))
        hits = []
        for index, row in enumerate(rows or ()):
            video_id = str(row.get("video_id") or "")
            segment = row.get("segment_index")
            evidence_id = (
                "research_"
                + video_id
                + "_"
                + str(segment if segment is not None else index)
            )
            published = str(
                row.get("published_at")
                or row.get("observed_at")
                or ""
            )
            if not published:
                continue
            source_ref = (
                "research/"
                + video_id
                + "#t="
                + str(row.get("start_seconds") or 0)
            )
            hits.append(RetrievalHit(
                evidence_id=evidence_id,
                source=self.source,
                content=str(row.get("text") or ""),
                score=max(0.0, 1.0 - index * 0.05),
                trust_level="external_verified",
                event_at=published,
                observed_at=published,
                source_ref=source_ref,
                metadata={
                    "video_id": video_id,
                    "title": str(row.get("title") or ""),
                    "author": str(row.get("author") or ""),
                    "start_seconds": row.get("start_seconds"),
                },
            ))
        return hits


class MemoryEvidenceRetriever:
    source = "memory"

    def __init__(self, memory_adapter, scope):
        if not hasattr(memory_adapter, "search"):
            raise TypeError("memory_adapter_required")
        self.memory_adapter = memory_adapter
        self.scope = str(scope)

    def search(self, query, limit=10, **kwargs):
        payload = self.memory_adapter.search(
            scope=self.scope,
            query=str(query),
            limit=int(limit),
            since=str(kwargs.get("since") or ""),
            until=str(kwargs.get("until") or ""),
        )
        hits = []
        graph = dict(payload.get("graph") or {})
        for index, row in enumerate(payload.get("episodes") or ()):
            evidence_id = str(
                row.get("episode_id")
                or "memory_episode_" + str(index)
            )
            event_at = str(
                row.get("event_at")
                or row.get("recorded_at")
                or ""
            )
            if not event_at:
                continue
            hits.append(RetrievalHit(
                evidence_id=evidence_id,
                source=self.source,
                content=str(row.get("content") or row.get("summary") or ""),
                score=max(0.0, float(row.get("score") or 0.0)),
                trust_level=str(
                    row.get("trust_level") or "internal_derived"
                ),
                event_at=event_at,
                observed_at=str(row.get("observed_at") or event_at),
                source_ref="memory/" + evidence_id,
                metadata={
                    "scope": self.scope,
                    "summary": str(row.get("summary") or ""),
                },
            ))
        for index, row in enumerate(payload.get("facts") or ()):
            evidence_id = str(
                row.get("fact_id")
                or "memory_fact_" + str(index)
            )
            event_at = str(
                row.get("valid_from")
                or row.get("recorded_at")
                or row.get("observed_at")
                or ""
            )
            if not event_at:
                continue
            content = " ".join(
                str(value)
                for value in (
                    row.get("subject_name"),
                    row.get("predicate"),
                    row.get("object_value"),
                )
                if str(value or "").strip()
            )
            hits.append(RetrievalHit(
                evidence_id=evidence_id,
                source=self.source,
                content=content or "结构化记忆事实",
                score=0.8,
                trust_level=str(
                    row.get("trust_level") or "internal_derived"
                ),
                event_at=event_at,
                observed_at=str(row.get("observed_at") or event_at),
                source_ref="memory/fact/" + evidence_id,
                metadata={
                    "scope": self.scope,
                    "fact": dict(row),
                    "graph": {
                        "nodes": list(graph.get("nodes") or ()),
                        "edges": list(graph.get("edges") or ()),
                        "truncated": bool(graph.get("truncated")),
                    },
                },
            ))
        return hits


__all__ = ["MemoryEvidenceRetriever", "ResearchEvidenceRetriever"]
