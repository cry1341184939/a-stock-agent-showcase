from __future__ import annotations

import sqlite3
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from harness.contracts import stable_hash


@dataclass(frozen=True)
class QuerySpec:
    query_id: str
    source_id: str
    database: str
    sql: str
    required: tuple
    fields: tuple


QUERIES = {
    "market.minute_window.v1": QuerySpec(
        query_id="market.minute_window.v1",
        source_id="data_store.minute_data",
        database="data_store",
        sql=(
            "SELECT date, code, time, price, volume, amount "
            "FROM minute_data WHERE date=? AND code=? "
            "ORDER BY time DESC LIMIT ?"
        ),
        required=("date", "code", "limit"),
        fields=("date", "code", "time", "price", "volume", "amount"),
    ),
}


class DataBroker:
    def __init__(self, databases, now_provider=None):
        self.databases = {
            key: Path(value).resolve()
            for key, value in dict(databases or {}).items()
        }
        self.now_provider = now_provider or (
            lambda: datetime.now().astimezone()
        )

    def _now(self):
        return self.now_provider()

    def _normalize_now(self, value):
        current = value if value is not None else self._now()
        if isinstance(current, str):
            current = datetime.fromisoformat(current)
        if current.tzinfo is None:
            current = current.astimezone()
        return current

    def query(self, query_id, params, now=None):
        params = dict(params or {})
        spec = QUERIES.get(str(query_id or ""))
        if spec is None:
            raise ValueError("unknown_query")
        missing = [
            item for item in spec.required
            if params.get(item) in (None, "")
        ]
        if missing:
            raise ValueError("missing_parameter:" + missing[0])
        db_path = self.databases.get(spec.database)
        if db_path is None or not db_path.exists():
            raise ValueError("database_unavailable:" + spec.database)
        limit = max(1, min(int(params.get("limit") or 100), 500))
        uri = db_path.as_uri() + "?mode=ro"
        connection = sqlite3.connect(uri, uri=True)
        connection.row_factory = sqlite3.Row
        try:
            rows = [
                dict(row)
                for row in connection.execute(
                    spec.sql,
                    (
                        str(params["date"]),
                        str(params["code"]),
                        limit + 1,
                    ),
                )
            ]
        finally:
            connection.close()
        truncated = len(rows) > limit
        rows = rows[:limit]
        observed = self._normalize_now(now)
        first_row = rows[0] if rows else {}
        event_at = (
            str(first_row.get("date", ""))
            + ":"
            + str(first_row.get("time", ""))
            if rows
            else "unknown"
        )
        missing_fields = [
            field for field in spec.fields
            if rows and field not in first_row
        ]
        return {
            "snapshot_id": "snapshot_" + uuid.uuid4().hex,
            "query_id": spec.query_id,
            "source_id": spec.source_id,
            "rows": rows,
            "row_count": len(rows),
            "truncated": truncated,
            "missing_fields": missing_fields,
            "trust_level": "authoritative",
            "event_at": event_at,
            "observed_at": observed.isoformat(timespec="seconds"),
            "recorded_at": observed.isoformat(timespec="seconds"),
            "valid_until": (
                observed + timedelta(minutes=5)
            ).isoformat(timespec="seconds"),
            "source_hash": stable_hash(rows),
        }

    def external_evidence(
        self,
        source_id,
        rows,
        event_at,
        observed_at="",
        citations=None,
    ):
        rows = list(rows or [])
        citations = list(citations or [])
        cited_rows = all(
            isinstance(row.get("citation"), str)
            and row.get("citation", "").startswith(("http://", "https://"))
            for row in rows
        )
        if not citations and not (rows and cited_rows):
            raise ValueError("citation_required")
        observed = self._normalize_now(observed_at or None)
        return {
            "snapshot_id": "snapshot_" + uuid.uuid4().hex,
            "query_id": "external.evidence.v1",
            "source_id": str(source_id or "external"),
            "rows": rows,
            "row_count": len(rows),
            "truncated": False,
            "missing_fields": [],
            "trust_level": "external_unverified",
            "event_at": str(event_at or "unknown"),
            "observed_at": observed.isoformat(timespec="seconds"),
            "recorded_at": observed.isoformat(timespec="seconds"),
            "valid_until": "unknown",
            "source_refs": citations,
            "source_hash": stable_hash(rows),
        }


__all__ = ["DataBroker", "QUERIES", "QuerySpec"]
