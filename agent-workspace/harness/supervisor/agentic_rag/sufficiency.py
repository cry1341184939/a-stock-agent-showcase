from __future__ import annotations

from datetime import datetime, timedelta


ACCEPTED_TRUST = frozenset({
    "authoritative",
    "internal_derived",
    "external_verified",
})


def _parse(value):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=datetime.now().astimezone().tzinfo)
    return parsed


class EvidenceSufficiencyChecker:
    def evaluate(
        self,
        hits,
        required_sources=(),
        max_age_days=7,
        now=None,
    ):
        rows = [
            item if hasattr(item, "to_dict") else dict(item)
            for item in hits or ()
        ]
        hits_dicts = [
            item.to_dict() if hasattr(item, "to_dict") else dict(item)
            for item in rows
        ]
        now = now or datetime.now().astimezone()
        required = {
            str(item) for item in required_sources or () if str(item)
        }
        present = {str(item.get("source") or "") for item in hits_dicts}
        missing = []
        if not hits_dicts:
            missing.append("no_evidence")
        for source in sorted(required - present):
            missing.append("source:" + source)
        stale = []
        cutoff = now - timedelta(days=max(0, float(max_age_days)))
        trusted_count = 0
        for item in hits_dicts:
            event_at = _parse(item.get("event_at"))
            if event_at is None or event_at < cutoff:
                stale.append(str(item.get("evidence_id") or ""))
            if str(item.get("trust_level") or "") in ACCEPTED_TRUST:
                trusted_count += 1
        if stale:
            missing.append("stale_evidence")
        if hits_dicts and not trusted_count:
            missing.append("trusted_evidence")
        conflicts = [
            {
                "evidence_id": str(item.get("evidence_id") or ""),
                "conflicts_with": list(item.get("conflicts_with") or []),
            }
            for item in hits_dicts
            if item.get("conflicts_with")
        ]
        sufficient = not missing and not conflicts
        return {
            "sufficient": sufficient,
            "answer_level": (
                "evidence_grounded"
                if sufficient
                else "clarify_or_reconcile"
            ),
            "missing_fields": list(dict.fromkeys(missing)),
            "conflicts": conflicts,
            "stale_evidence_ids": stale,
            "source_count": len(present),
            "hit_count": len(hits_dicts),
            "trusted_count": trusted_count,
        }


__all__ = ["EvidenceSufficiencyChecker"]
