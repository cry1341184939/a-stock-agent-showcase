from __future__ import annotations

from .contracts import EvidencePack, RetrievalQuery


class AgenticRagController:
    def __init__(self, gateway, sufficiency_checker):
        self.gateway = gateway
        self.sufficiency_checker = sufficiency_checker

    def run(
        self,
        goal,
        required_sources,
        planner,
        max_age_days=7,
        scope="",
        since="",
        until="",
    ):
        if not callable(planner):
            raise TypeError("rag_planner_required")
        self.gateway.reset()
        hits = []
        queries = []
        duplicate_only = False
        stop_reason = ""
        for _ in range(max(2, int(self.gateway.budget.max_calls) + 2)):
            pack = EvidencePack(
                hits=tuple(hits),
                queries=tuple(queries),
                missing_fields=(),
                conflicts=(),
                answer_level="insufficient",
                budget=self.gateway.budget,
            )
            sufficiency = self.sufficiency_checker.evaluate(
                hits,
                required_sources=required_sources,
                max_age_days=max_age_days,
            )
            state = {
                "goal": str(goal),
                "pack": pack.to_dict(),
                "sufficiency": sufficiency,
                "retrieval_calls": self.gateway.calls,
                "remaining_calls": max(
                    0,
                    int(self.gateway.budget.max_calls)
                    - self.gateway.calls,
                ),
            }
            decision = dict(planner(state) or {})
            action = str(decision.get("decision") or "")
            if action == "stop":
                stop_reason = (
                    "sufficient_evidence"
                    if sufficiency["sufficient"]
                    else "planner_stopped"
                )
                break
            if action == "clarify":
                stop_reason = "clarification_required"
                break
            if action != "retrieve":
                return self._result(
                    False,
                    "rag_decision_invalid",
                    hits,
                    queries,
                    sufficiency,
                )
            requested = list(decision.get("queries") or ())
            if not requested:
                return self._result(
                    False,
                    "rag_queries_required",
                    hits,
                    queries,
                    sufficiency,
                )
            duplicate_only = True
            for item in requested:
                item = dict(item or {})
                source = str(item.get("source") or "").strip()
                text = str(item.get("query") or "").strip()
                if not source or not text:
                    return self._result(
                        False,
                        "rag_query_invalid",
                        hits,
                        queries,
                        sufficiency,
                    )
                query = RetrievalQuery(
                    query=text,
                    sources=(source,),
                    scope=str(scope),
                    since=str(since),
                    until=str(until),
                    limit=int(item.get("limit") or 10),
                    purpose=str(item.get("purpose") or ""),
                )
                result = self.gateway.retrieve(query)
                queries.append({
                    "source": source,
                    "query": text,
                    "fingerprint": query.fingerprint(),
                    "duplicate_blocked": result["duplicate_blocked"],
                    "error_code": result["error_code"],
                })
                if result["budget_exhausted"]:
                    stop_reason = "budget_exhausted"
                    break
                if not result["ok"]:
                    return self._result(
                        False,
                        result["error_code"] or "retrieval_failed",
                        hits,
                        queries,
                        sufficiency,
                    )
                if result["hits"]:
                    duplicate_only = False
                    existing = {item.evidence_id for item in hits}
                    for item in result["hits"]:
                        from .contracts import RetrievalHit

                        hit = RetrievalHit(**item)
                        if hit.evidence_id not in existing:
                            hits.append(hit)
                            existing.add(hit.evidence_id)
            if stop_reason == "budget_exhausted":
                break
            if duplicate_only:
                sufficiency = self.sufficiency_checker.evaluate(
                    hits,
                    required_sources=required_sources,
                    max_age_days=max_age_days,
                )
                return self._result(
                    False,
                    "retrieval_no_progress",
                    hits,
                    queries,
                    sufficiency,
                    stop_reason="no_progress",
                )
        sufficiency = self.sufficiency_checker.evaluate(
            hits,
            required_sources=required_sources,
            max_age_days=max_age_days,
        )
        return self._result(
            sufficiency["sufficient"],
            (
                ""
                if sufficiency["sufficient"]
                else "insufficient_evidence"
            ),
            hits,
            queries,
            sufficiency,
            stop_reason=stop_reason,
        )

    def _result(
        self,
        ok,
        error_code,
        hits,
        queries,
        sufficiency,
        stop_reason="",
    ):
        pack = EvidencePack(
            hits=tuple(hits),
            queries=tuple(queries),
            missing_fields=tuple(sufficiency["missing_fields"]),
            conflicts=tuple(sufficiency["conflicts"]),
            answer_level=sufficiency["answer_level"],
            budget=self.gateway.budget,
        )
        return {
            "ok": bool(ok),
            "error_code": str(error_code or ""),
            "stop_reason": str(stop_reason or ""),
            "pack": pack.to_dict(),
            "sufficiency": dict(sufficiency),
            "retrieval_calls": int(self.gateway.calls),
            "outside_knowledge_disclosed": True,
        }


__all__ = ["AgenticRagController"]
