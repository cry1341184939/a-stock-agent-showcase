from __future__ import annotations

import re


DATE_RE = re.compile(r"(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)")
NEGATIONS = ("不是", "并非", "没有", "未", "禁止", "不能", "非")


class QueryRewriter:
    def rewrite(
        self,
        query,
        entities=(),
        scope="",
        since="",
        until="",
    ):
        text = " ".join(str(query or "").split())
        if not text:
            raise ValueError("query_required")
        normalized_entities = [
            str(item).strip()
            for item in entities or ()
            if str(item).strip()
        ]
        preserved = [
            name for name in normalized_entities
            if name in text or (len(name) >= 2 and name[:2] in text)
        ]
        dates = DATE_RE.findall(text)
        if since:
            dates.append(str(since))
        if until:
            dates.append(str(until))
        dates = list(dict.fromkeys(dates))
        negations = [
            token for token in NEGATIONS if token in text
        ]
        return {
            "original_query": text,
            "normalized_query": text,
            "entities": normalized_entities,
            "preserved_entities": preserved,
            "time_filters": dates,
            "negations": negations,
            "scope": str(scope or ""),
            "network_access": False,
        }


__all__ = ["QueryRewriter"]
