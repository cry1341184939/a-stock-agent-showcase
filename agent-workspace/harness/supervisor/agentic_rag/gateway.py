from __future__ import annotations

from .contracts import (
    RetrievalBudget,
    RetrievalHit,
    RetrievalResult,
)


class RetrievalGateway:
    def __init__(self, retrievers, budget=None):
        self.retrievers = {
            str(name): retriever
            for name, retriever in dict(retrievers or {}).items()
        }
        self.budget = budget or RetrievalBudget()
        self.calls = 0
        self.seen = set()

    def reset(self):
        self.calls = 0
        self.seen.clear()

    def retrieve(self, query):
        unknown = set(query.sources) - set(self.retrievers)
        if unknown:
            return RetrievalResult(
                False,
                error_code="source_not_registered",
                calls=self.calls,
            ).to_dict()
        fingerprint = query.fingerprint()
        if fingerprint in self.seen:
            return RetrievalResult(
                True,
                duplicate_blocked=True,
                calls=self.calls,
            ).to_dict()
        if self.calls >= int(self.budget.max_calls):
            return RetrievalResult(
                False,
                error_code="retrieval_budget_exhausted",
                budget_exhausted=True,
                calls=self.calls,
            ).to_dict()
        self.seen.add(fingerprint)
        self.calls += 1
        hits = []
        for source in query.sources:
            retriever = self.retrievers[source]
            rows = retriever.search(
                query.query,
                limit=max(1, int(query.limit)),
                scope=query.scope,
                since=query.since,
                until=query.until,
            )
            for item in rows or ():
                if isinstance(item, RetrievalHit):
                    hit = item
                elif isinstance(item, dict):
                    hit = RetrievalHit(**item)
                else:
                    raise ValueError("retrieval_hit_invalid")
                hits.append(hit)
                if len(hits) >= int(self.budget.max_hits):
                    break
            if len(hits) >= int(self.budget.max_hits):
                break
        deduped = {}
        for item in hits:
            deduped.setdefault(item.evidence_id, item)
        return RetrievalResult(
            True,
            hits=tuple(deduped.values()),
            calls=self.calls,
        ).to_dict()


__all__ = ["RetrievalGateway"]
