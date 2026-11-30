from __future__ import annotations

from dataclasses import asdict, dataclass, field

from harness.contracts import stable_hash


TRUST_LEVELS = frozenset({
    "authoritative",
    "internal_derived",
    "external_verified",
    "external_unverified",
    "model_candidate",
})


@dataclass(frozen=True)
class RetrievalBudget:
    max_calls: int = 4
    max_hits: int = 20
    max_graph_hops: int = 2
    max_chars: int = 12000

    def __post_init__(self):
        for name in (
            "max_calls",
            "max_hits",
            "max_graph_hops",
            "max_chars",
        ):
            if int(getattr(self, name)) < 1:
                raise ValueError("retrieval_budget_invalid:" + name)

    def to_dict(self):
        return asdict(self)


@dataclass(frozen=True)
class RetrievalQuery:
    query: str
    sources: tuple
    scope: str = ""
    since: str = ""
    until: str = ""
    limit: int = 10
    purpose: str = ""

    def __post_init__(self):
        if not str(self.query or "").strip():
            raise ValueError("retrieval_query_required")
        if not self.sources:
            raise ValueError("retrieval_sources_required")
        object.__setattr__(
            self,
            "sources",
            tuple(str(item) for item in self.sources if item),
        )
        if int(self.limit) < 1:
            raise ValueError("retrieval_limit_invalid")

    def fingerprint(self):
        return stable_hash({
            "query": " ".join(str(self.query).split()),
            "sources": sorted(self.sources),
            "scope": self.scope,
            "since": self.since,
            "until": self.until,
            "limit": int(self.limit),
            "purpose": self.purpose,
        })


@dataclass(frozen=True)
class RetrievalHit:
    evidence_id: str
    source: str
    content: str
    score: float
    trust_level: str
    event_at: str
    observed_at: str
    source_ref: str
    conflicts_with: tuple = ()
    metadata: dict = field(default_factory=dict)

    def __post_init__(self):
        for name in (
            "evidence_id",
            "source",
            "content",
            "event_at",
            "observed_at",
            "source_ref",
        ):
            if not str(getattr(self, name) or "").strip():
                raise ValueError("retrieval_hit_field_required:" + name)
        if self.trust_level not in TRUST_LEVELS:
            raise ValueError("retrieval_trust_level_invalid")
        object.__setattr__(
            self,
            "conflicts_with",
            tuple(str(item) for item in self.conflicts_with if item),
        )

    def to_dict(self):
        return {
            "evidence_id": self.evidence_id,
            "source": self.source,
            "content": self.content,
            "score": float(self.score),
            "trust_level": self.trust_level,
            "event_at": self.event_at,
            "observed_at": self.observed_at,
            "source_ref": self.source_ref,
            "conflicts_with": list(self.conflicts_with),
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True)
class RetrievalResult:
    ok: bool
    hits: tuple = ()
    error_code: str = ""
    duplicate_blocked: bool = False
    budget_exhausted: bool = False
    calls: int = 0

    def to_dict(self):
        return {
            "ok": bool(self.ok),
            "hits": [item.to_dict() for item in self.hits],
            "error_code": self.error_code,
            "duplicate_blocked": bool(self.duplicate_blocked),
            "budget_exhausted": bool(self.budget_exhausted),
            "calls": int(self.calls),
        }


@dataclass(frozen=True)
class EvidencePack:
    hits: tuple
    queries: tuple
    missing_fields: tuple = ()
    conflicts: tuple = ()
    answer_level: str = "insufficient"
    budget: RetrievalBudget = field(default_factory=RetrievalBudget)

    def to_dict(self):
        return {
            "hits": [item.to_dict() for item in self.hits],
            "queries": [dict(item) for item in self.queries],
            "missing_fields": list(self.missing_fields),
            "conflicts": [dict(item) for item in self.conflicts],
            "answer_level": self.answer_level,
            "budget": self.budget.to_dict(),
        }


__all__ = [
    "EvidencePack",
    "RetrievalBudget",
    "RetrievalHit",
    "RetrievalQuery",
    "RetrievalResult",
    "TRUST_LEVELS",
]
