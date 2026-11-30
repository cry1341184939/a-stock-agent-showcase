from __future__ import annotations

import json
import math
import re
import sqlite3
import threading
from collections import deque
from contextlib import closing
from pathlib import Path

from .contracts import (
    ENTITY_TYPES,
    EPISODE_KINDS,
    FACT_STATUSES,
    MAX_CONTENT_CHARS,
    MAX_METADATA_CHARS,
    MAX_SUMMARY_CHARS,
    RETENTION_STATUSES,
    MemoryError,
    canonical_json,
    normalize_entity_type,
    normalize_scope,
    normalize_scopes,
    normalize_source_refs,
    normalize_time,
    normalize_trust,
    stable_hash,
    stable_id,
    utc_now,
)
from .redaction import redact_memory_text, redact_memory_value


SCHEMA_VERSION = 1


class MemoryStore:
    def __init__(self, db_path):
        self.db_path = Path(db_path).expanduser().resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._migrate()

    def _connect(self):
        connection = sqlite3.connect(
            str(self.db_path),
            timeout=0.25,
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=250")
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA synchronous=NORMAL")
        return connection

    def _migrate(self):
        with self._lock, closing(self._connect()) as connection:
            try:
                connection.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS schema_migrations(
                        version INTEGER PRIMARY KEY,
                        applied_at TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS working_states(
                        scope TEXT NOT NULL,
                        session_id TEXT NOT NULL,
                        task_id TEXT NOT NULL DEFAULT '',
                        conversation_id TEXT NOT NULL DEFAULT '',
                        run_id TEXT NOT NULL DEFAULT '',
                        status TEXT NOT NULL,
                        checkpoint_json TEXT NOT NULL DEFAULT '{}',
                        pending_action_json TEXT NOT NULL DEFAULT '{}',
                        version INTEGER NOT NULL DEFAULT 1,
                        updated_at TEXT NOT NULL,
                        recorded_at TEXT NOT NULL,
                        PRIMARY KEY(scope, session_id, task_id)
                    );

                    CREATE TABLE IF NOT EXISTS episodes(
                        episode_id TEXT PRIMARY KEY,
                        scope TEXT NOT NULL,
                        session_id TEXT NOT NULL,
                        conversation_id TEXT NOT NULL DEFAULT '',
                        task_id TEXT NOT NULL DEFAULT '',
                        run_id TEXT NOT NULL DEFAULT '',
                        kind TEXT NOT NULL,
                        role TEXT NOT NULL DEFAULT '',
                        summary TEXT NOT NULL DEFAULT '',
                        content TEXT NOT NULL,
                        event_at TEXT NOT NULL,
                        observed_at TEXT NOT NULL,
                        recorded_at TEXT NOT NULL,
                        trust_level TEXT NOT NULL,
                        sensitivity TEXT NOT NULL DEFAULT 'normal',
                        source_refs_json TEXT NOT NULL DEFAULT '[]',
                        metadata_json TEXT NOT NULL DEFAULT '{}',
                        content_hash TEXT NOT NULL,
                        idempotency_key TEXT NOT NULL,
                        retention_status TEXT NOT NULL DEFAULT 'active',
                        redacted INTEGER NOT NULL DEFAULT 0,
                        UNIQUE(scope, idempotency_key)
                    );
                    CREATE INDEX IF NOT EXISTS idx_episodes_scope_time
                        ON episodes(scope, event_at DESC);
                    CREATE INDEX IF NOT EXISTS idx_episodes_session
                        ON episodes(scope, session_id, recorded_at DESC);
                    CREATE INDEX IF NOT EXISTS idx_episodes_conversation
                        ON episodes(scope, conversation_id, recorded_at DESC);
                    CREATE INDEX IF NOT EXISTS idx_episodes_task
                        ON episodes(scope, task_id, recorded_at DESC);

                    CREATE VIRTUAL TABLE IF NOT EXISTS episode_fts
                    USING fts5(
                        episode_id UNINDEXED,
                        summary,
                        content,
                        tokenize='unicode61'
                    );

                    CREATE TABLE IF NOT EXISTS entities(
                        entity_id TEXT PRIMARY KEY,
                        scope TEXT NOT NULL,
                        entity_type TEXT NOT NULL,
                        canonical_name TEXT NOT NULL,
                        aliases_json TEXT NOT NULL DEFAULT '[]',
                        source_refs_json TEXT NOT NULL DEFAULT '[]',
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        UNIQUE(scope, entity_type, canonical_name)
                    );
                    CREATE INDEX IF NOT EXISTS idx_entities_name
                        ON entities(scope, canonical_name);

                    CREATE TABLE IF NOT EXISTS episode_entities(
                        episode_id TEXT NOT NULL,
                        entity_id TEXT NOT NULL,
                        mention TEXT NOT NULL DEFAULT '',
                        confidence REAL NOT NULL DEFAULT 1.0,
                        PRIMARY KEY(episode_id, entity_id),
                        FOREIGN KEY(episode_id)
                            REFERENCES episodes(episode_id)
                            ON DELETE CASCADE,
                        FOREIGN KEY(entity_id)
                            REFERENCES entities(entity_id)
                            ON DELETE CASCADE
                    );

                    CREATE TABLE IF NOT EXISTS facts(
                        fact_id TEXT PRIMARY KEY,
                        scope TEXT NOT NULL,
                        subject_entity_id TEXT NOT NULL,
                        predicate TEXT NOT NULL,
                        object_value TEXT NOT NULL DEFAULT '',
                        object_entity_id TEXT,
                        status TEXT NOT NULL,
                        trust_level TEXT NOT NULL,
                        confidence REAL NOT NULL DEFAULT 0.5,
                        valid_from TEXT,
                        valid_until TEXT,
                        source_episode_id TEXT,
                        source_refs_json TEXT NOT NULL DEFAULT '[]',
                        created_at TEXT NOT NULL,
                        activated_at TEXT,
                        idempotency_key TEXT NOT NULL,
                        retention_status TEXT NOT NULL DEFAULT 'active',
                        UNIQUE(scope, idempotency_key),
                        FOREIGN KEY(subject_entity_id)
                            REFERENCES entities(entity_id),
                        FOREIGN KEY(object_entity_id)
                            REFERENCES entities(entity_id)
                    );
                    CREATE INDEX IF NOT EXISTS idx_facts_scope_status
                        ON facts(scope, status, created_at DESC);

                    CREATE VIRTUAL TABLE IF NOT EXISTS fact_fts
                    USING fts5(
                        fact_id UNINDEXED,
                        predicate,
                        object_value,
                        tokenize='unicode61'
                    );

                    CREATE TABLE IF NOT EXISTS entity_relations(
                        relation_id TEXT PRIMARY KEY,
                        scope TEXT NOT NULL,
                        from_entity_id TEXT NOT NULL,
                        relation_type TEXT NOT NULL,
                        to_entity_id TEXT NOT NULL,
                        status TEXT NOT NULL,
                        trust_level TEXT NOT NULL,
                        confidence REAL NOT NULL DEFAULT 0.5,
                        source_episode_id TEXT,
                        source_refs_json TEXT NOT NULL DEFAULT '[]',
                        created_at TEXT NOT NULL,
                        activated_at TEXT,
                        idempotency_key TEXT NOT NULL,
                        retention_status TEXT NOT NULL DEFAULT 'active',
                        UNIQUE(scope, idempotency_key),
                        FOREIGN KEY(from_entity_id)
                            REFERENCES entities(entity_id),
                        FOREIGN KEY(to_entity_id)
                            REFERENCES entities(entity_id)
                    );
                    CREATE INDEX IF NOT EXISTS idx_relations_from
                        ON entity_relations(scope, from_entity_id);
                    CREATE INDEX IF NOT EXISTS idx_relations_to
                        ON entity_relations(scope, to_entity_id);

                    CREATE TABLE IF NOT EXISTS forget_requests(
                        request_id TEXT PRIMARY KEY,
                        scope TEXT NOT NULL,
                        target_type TEXT NOT NULL,
                        target_id TEXT NOT NULL,
                        reason TEXT NOT NULL DEFAULT '',
                        status TEXT NOT NULL,
                        source_refs_json TEXT NOT NULL DEFAULT '[]',
                        created_at TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS memory_actions(
                        action_id TEXT PRIMARY KEY,
                        scope TEXT NOT NULL,
                        action_type TEXT NOT NULL,
                        payload_hash TEXT NOT NULL,
                        payload_json TEXT NOT NULL DEFAULT '{}',
                        target_id TEXT NOT NULL,
                        confirmation_phrase TEXT NOT NULL,
                        expires_at TEXT NOT NULL,
                        consumed_at TEXT,
                        created_at TEXT NOT NULL,
                        status TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS memory_events(
                        event_id TEXT PRIMARY KEY,
                        scope TEXT NOT NULL,
                        kind TEXT NOT NULL,
                        status TEXT NOT NULL,
                        duration_ms REAL,
                        details_json TEXT NOT NULL DEFAULT '{}',
                        created_at TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_memory_events_kind
                        ON memory_events(kind, status, created_at DESC);
                    """
                )
                connection.execute(
                    "INSERT OR IGNORE INTO schema_migrations"
                    "(version, applied_at) VALUES(?,?)",
                    (SCHEMA_VERSION, utc_now()),
                )
                action_columns = {
                    row[1]
                    for row in connection.execute(
                        "PRAGMA table_info(memory_actions)"
                    )
                }
                if "payload_json" not in action_columns:
                    connection.execute(
                        "ALTER TABLE memory_actions "
                        "ADD COLUMN payload_json TEXT NOT NULL DEFAULT '{}'"
                    )
                connection.commit()
            except sqlite3.OperationalError as exc:
                if "fts5" in str(exc).lower():
                    raise MemoryError(
                        "fts5_unavailable",
                        "当前 SQLite 未启用 FTS5",
                    ) from exc
                raise

    def _record_event(
        self,
        connection,
        *,
        scope,
        kind,
        status,
        details=None,
        duration_ms=None,
    ):
        connection.execute(
            "INSERT INTO memory_events("
            "event_id,scope,kind,status,duration_ms,"
            "details_json,created_at"
            ") VALUES(?,?,?,?,?,?,?)",
            (
                stable_id("evt_", kind, scope, utc_now(), stable_hash(details)),
                scope,
                kind,
                status,
                duration_ms,
                canonical_json(details or {}),
                utc_now(),
            ),
        )

    @staticmethod
    def _json(value):
        return canonical_json(value if value is not None else {})

    @staticmethod
    def _loads(value, default):
        try:
            return json.loads(value) if value else default
        except Exception:
            return default

    def _episode_from_row(self, row):
        item = dict(row)
        item["source_refs"] = self._loads(
            item.pop("source_refs_json", "[]"),
            [],
        )
        item["metadata"] = self._loads(
            item.pop("metadata_json", "{}"),
            {},
        )
        item["redacted"] = bool(item.get("redacted"))
        return item

    def _fact_from_row(self, row):
        item = dict(row)
        item["source_refs"] = self._loads(
            item.pop("source_refs_json", "[]"),
            [],
        )
        item["confidence"] = float(item.get("confidence") or 0.0)
        item["retention_status"] = str(
            item.get("retention_status") or "active"
        )
        return item

    def health(self):
        with self._lock, closing(self._connect()) as connection:
            integrity = str(
                connection.execute("PRAGMA integrity_check").fetchone()[0]
            )
            quick_check = str(
                connection.execute("PRAGMA quick_check").fetchone()[0]
            )
            schema_version = int(
                connection.execute(
                    "SELECT COALESCE(MAX(version),0) "
                    "FROM schema_migrations"
                ).fetchone()[0]
            )
            connection.execute("SELECT COUNT(*) FROM episode_fts").fetchone()
            counts = {}
            for table in (
                "episodes",
                "working_states",
                "entities",
                "facts",
                "entity_relations",
                "forget_requests",
                "memory_actions",
                "memory_events",
            ):
                counts[table] = int(
                    connection.execute(
                        f"SELECT COUNT(*) FROM {table}"
                    ).fetchone()[0]
                )
            latest = connection.execute(
                "SELECT MAX(recorded_at) FROM episodes"
            ).fetchone()[0]
        return {
            "ok": integrity == "ok" and quick_check == "ok",
            "status": (
                "ok"
                if integrity == "ok" and quick_check == "ok"
                else "degraded"
            ),
            "db_path": str(self.db_path),
            "db_bytes": (
                self.db_path.stat().st_size
                if self.db_path.exists()
                else 0
            ),
            "schema_version": schema_version,
            "integrity": integrity,
            "quick_check": quick_check,
            "fts5": True,
            "counts": counts,
            "latest_episode_at": latest or "",
            "observed_at": utc_now(),
        }

    def write_episode(
        self,
        *,
        scope,
        session_id,
        kind,
        content,
        idempotency_key,
        conversation_id="",
        task_id="",
        run_id="",
        role="",
        summary="",
        event_at="",
        observed_at="",
        trust_level="system_derived",
        sensitivity="normal",
        source_refs=None,
        metadata=None,
    ):
        scope = normalize_scope(scope)
        session_id = str(session_id or "").strip()
        if not session_id:
            raise MemoryError("session_id_required", "会话ID不能为空")
        kind = str(kind or "").strip().lower()
        if kind not in EPISODE_KINDS:
            raise MemoryError("episode_kind_invalid", "情景类型未登记")
        trust_level = normalize_trust(trust_level)
        source_refs = normalize_source_refs(source_refs)

        raw_content = str(content or "")
        raw_summary = str(summary or "")
        if not raw_content and not raw_summary:
            raise MemoryError(
                "episode_content_required",
                "情景内容不能为空",
            )
        if len(raw_content) > MAX_CONTENT_CHARS:
            raise MemoryError(
                "episode_content_too_large",
                "情景内容超过大小限制",
            )
        if len(raw_summary) > MAX_SUMMARY_CHARS:
            raw_summary = raw_summary[:MAX_SUMMARY_CHARS]

        cleaned_content, content_redacted = redact_memory_text(
            raw_content
        )
        cleaned_summary, summary_redacted = redact_memory_text(
            raw_summary
        )
        cleaned_refs, refs_redacted = redact_memory_value(source_refs)
        cleaned_metadata, metadata_redacted = redact_memory_value(
            dict(metadata or {})
        )
        if len(canonical_json(cleaned_metadata)) > MAX_METADATA_CHARS:
            raise MemoryError(
                "episode_metadata_too_large",
                "情景元数据超过大小限制",
            )
        redacted = any((
            content_redacted,
            summary_redacted,
            refs_redacted,
            metadata_redacted,
        ))
        recorded_at = utc_now()
        event_at = normalize_time(event_at, default=recorded_at)
        observed_at = normalize_time(
            observed_at,
            default=recorded_at,
        )
        idempotency_key = str(idempotency_key or "").strip()
        if not idempotency_key:
            raise MemoryError(
                "idempotency_key_required",
                "情景幂等键不能为空",
            )
        content_hash = stable_hash({
            "summary": cleaned_summary,
            "content": cleaned_content,
            "source_refs": cleaned_refs,
            "metadata": cleaned_metadata,
        })
        episode_id = stable_id(
            "ep_",
            scope,
            idempotency_key,
        )

        with self._lock, closing(self._connect()) as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                existing = connection.execute(
                    "SELECT * FROM episodes "
                    "WHERE scope=? AND idempotency_key=?",
                    (scope, idempotency_key),
                ).fetchone()
                if existing is not None:
                    self._record_event(
                        connection,
                        scope=scope,
                        kind="episode.write",
                        status="deduplicated",
                        details={"episode_id": existing["episode_id"]},
                    )
                    connection.commit()
                    item = self._episode_from_row(existing)
                    item["deduplicated"] = True
                    return item

                connection.execute(
                    "INSERT INTO episodes("
                    "episode_id,scope,session_id,conversation_id,"
                    "task_id,run_id,kind,role,summary,content,"
                    "event_at,observed_at,recorded_at,trust_level,"
                    "sensitivity,source_refs_json,metadata_json,"
                    "content_hash,idempotency_key,retention_status,"
                    "redacted"
                    ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        episode_id,
                        scope,
                        session_id,
                        str(conversation_id or ""),
                        str(task_id or ""),
                        str(run_id or ""),
                        kind,
                        str(role or ""),
                        cleaned_summary,
                        cleaned_content,
                        event_at,
                        observed_at,
                        recorded_at,
                        trust_level,
                        str(sensitivity or "normal"),
                        self._json(cleaned_refs),
                        self._json(cleaned_metadata),
                        content_hash,
                        idempotency_key,
                        "active",
                        1 if redacted else 0,
                    ),
                )
                connection.execute(
                    "INSERT INTO episode_fts("
                    "episode_id,summary,content"
                    ") VALUES(?,?,?)",
                    (episode_id, cleaned_summary, cleaned_content),
                )
                self._record_event(
                    connection,
                    scope=scope,
                    kind="episode.write",
                    status="succeeded",
                    details={
                        "episode_id": episode_id,
                        "redacted": redacted,
                        "kind": kind,
                    },
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
            saved = connection.execute(
                "SELECT * FROM episodes WHERE episode_id=?",
                (episode_id,),
            ).fetchone()
        item = self._episode_from_row(saved)
        item["deduplicated"] = False
        return item

    def get_episode(self, episode_id):
        with self._lock, closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT * FROM episodes WHERE episode_id=?",
                (str(episode_id or ""),),
            ).fetchone()
        if row is None:
            raise MemoryError(
                "episode_not_found",
                "情景记录不存在",
            )
        return self._episode_from_row(row)

    @staticmethod
    def _fts_query(query):
        tokens = re.findall(
            r"[\w\u3400-\u9fff.-]+",
            str(query or ""),
            flags=re.UNICODE,
        )[:8]
        return " OR ".join(
            '"' + token.replace('"', '""') + '"'
            for token in tokens
            if token
        )

    def _filtered_episode_sql(
        self,
        *,
        scopes,
        trust_levels,
        since,
        until,
    ):
        clauses = [
            "e.scope IN (" + ",".join("?" for _ in scopes) + ")",
            "e.retention_status='active'",
        ]
        values = list(scopes)
        if trust_levels:
            clauses.append(
                "e.trust_level IN ("
                + ",".join("?" for _ in trust_levels)
                + ")"
            )
            values.extend(trust_levels)
        if since:
            clauses.append("e.event_at>=?")
            values.append(normalize_time(since))
        if until:
            clauses.append("e.event_at<=?")
            values.append(normalize_time(until))
        return " AND ".join(clauses), values

    def search(
        self,
        *,
        scope=None,
        scopes=None,
        query="",
        limit=10,
        trust_levels=None,
        since="",
        until="",
    ):
        normalized_scopes = normalize_scopes(scope, scopes)
        limit = max(1, min(int(limit or 10), 50))
        normalized_trust = []
        for value in trust_levels or ():
            trust = normalize_trust(value)
            if trust not in normalized_trust:
                normalized_trust.append(trust)
        where, values = self._filtered_episode_sql(
            scopes=normalized_scopes,
            trust_levels=normalized_trust,
            since=since,
            until=until,
        )
        query = str(query or "").strip()
        rows = []
        fallback = not bool(query)
        with self._lock, closing(self._connect()) as connection:
            if query:
                fts = self._fts_query(query)
                if fts:
                    try:
                        rows = connection.execute(
                            "SELECT e.*, bm25(episode_fts) AS rank "
                            "FROM episode_fts "
                            "JOIN episodes e "
                            "ON e.episode_id=episode_fts.episode_id "
                            f"WHERE episode_fts MATCH ? AND {where} "
                            "ORDER BY rank ASC "
                            "LIMIT ?",
                            [fts, *values, limit],
                        ).fetchall()
                    except sqlite3.OperationalError:
                        rows = []
                fallback = not bool(rows)
            if fallback:
                pattern = "%" + query + "%" if query else "%"
                rows = connection.execute(
                    "SELECT e.*, 0.0 AS rank FROM episodes e "
                    f"WHERE {where} "
                    "AND (e.summary LIKE ? OR e.content LIKE ?) "
                    "ORDER BY e.event_at DESC "
                    "LIMIT ?",
                    [*values, pattern, pattern, limit],
                ).fetchall()
        episodes = []
        for row in rows:
            item = self._episode_from_row(row)
            item["score"] = round(
                max(0.0, -float(row["rank"] or 0.0)),
                6,
            )
            item["match_reason"] = (
                "bm25" if query and not fallback else "recent_or_phrase"
            )
            episodes.append(item)
        facts = self.list_facts(
            scope=normalized_scopes[0],
            query=query,
            limit=limit,
        ) if query else []
        seed_ids = []
        for fact in facts:
            for key in ("subject_entity_id", "object_entity_id"):
                entity_id = str(fact.get(key) or "")
                if entity_id and entity_id not in seed_ids:
                    seed_ids.append(entity_id)
        if query:
            for entity in self.find_entities(
                scope=normalized_scopes[0],
                query=query,
                limit=5,
            ):
                entity_id = entity["entity_id"]
                if entity_id not in seed_ids:
                    seed_ids.append(entity_id)
        graph_nodes = {}
        graph_edges = {}
        graph_truncated = False
        for entity_id in seed_ids[:3]:
            graph = self.graph_neighborhood(
                scope=normalized_scopes[0],
                entity_id=entity_id,
                max_hops=2,
                max_nodes=20,
                max_edges=30,
            )
            graph_truncated = (
                graph_truncated or bool(graph.get("truncated"))
            )
            for node in graph.get("nodes") or []:
                graph_nodes.setdefault(node["entity_id"], node)
            for edge in graph.get("edges") or []:
                graph_edges.setdefault(edge["edge_id"], edge)
        return {
            "ok": True,
            "query": query,
            "scopes": list(normalized_scopes),
            "episodes": episodes,
            "facts": facts,
            "graph": {
                "nodes": list(graph_nodes.values()),
                "edges": list(graph_edges.values()),
                "truncated": graph_truncated,
            },
        }

    def _ensure_entity(
        self,
        connection,
        *,
        scope,
        name,
        entity_type,
        source_refs,
    ):
        name = str(name or "").strip()
        if not name:
            raise MemoryError("entity_name_required", "实体名称不能为空")
        entity_type = normalize_entity_type(entity_type)
        existing = connection.execute(
            "SELECT * FROM entities "
            "WHERE scope=? AND entity_type=? AND canonical_name=?",
            (scope, entity_type, name),
        ).fetchone()
        if existing is not None:
            return dict(existing)
        now = utc_now()
        entity_id = stable_id(
            "ent_",
            scope,
            entity_type,
            name.lower(),
        )
        connection.execute(
            "INSERT INTO entities("
            "entity_id,scope,entity_type,canonical_name,"
            "aliases_json,source_refs_json,created_at,updated_at"
            ") VALUES(?,?,?,?,?,?,?,?)",
            (
                entity_id,
                scope,
                entity_type,
                name,
                "[]",
                self._json(source_refs),
                now,
                now,
            ),
        )
        return {
            "entity_id": entity_id,
            "scope": scope,
            "entity_type": entity_type,
            "canonical_name": name,
            "aliases_json": "[]",
            "source_refs_json": self._json(source_refs),
            "created_at": now,
            "updated_at": now,
        }

    def upsert_structured_candidate(
        self,
        *,
        scope,
        subject_name,
        predicate,
        object_value,
        source_refs=None,
        subject_type="topic",
        object_type="",
        object_entity_name="",
        confidence=0.5,
        trust_level="model_generated",
        source_episode_id="",
        valid_from="",
        valid_until="",
    ):
        scope = normalize_scope(scope)
        source_refs, refs_redacted = redact_memory_value(
            normalize_source_refs(source_refs)
        )
        if not source_refs:
            raise MemoryError(
                "source_refs_required",
                "候选事实必须提供来源",
            )
        subject_name, subject_redacted = redact_memory_text(
            subject_name
        )
        predicate, predicate_redacted = redact_memory_text(
            predicate
        )
        object_value, object_redacted = redact_memory_text(
            object_value
        )
        object_entity_name, object_name_redacted = (
            redact_memory_text(object_entity_name)
        )
        predicate = predicate.strip()
        object_value = object_value.strip()
        if not predicate or not object_value:
            raise MemoryError(
                "fact_content_required",
                "事实谓词和值不能为空",
            )
        trust_level = normalize_trust(
            trust_level,
            default="model_generated",
        )
        confidence = max(0.0, min(float(confidence or 0.0), 1.0))
        idempotency_key = stable_hash({
            "subject": str(subject_name or "").strip().lower(),
            "predicate": predicate.lower(),
            "object": object_value.lower(),
            "object_type": str(object_type or ""),
        })
        fact_id = stable_id("fact_", scope, idempotency_key)
        now = utc_now()
        with self._lock, closing(self._connect()) as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                subject = self._ensure_entity(
                    connection,
                    scope=scope,
                    name=subject_name,
                    entity_type=subject_type,
                    source_refs=source_refs,
                )
                obj = None
                if object_type or object_entity_name:
                    obj = self._ensure_entity(
                        connection,
                        scope=scope,
                        name=object_entity_name or object_value,
                        entity_type=object_type or "topic",
                        source_refs=source_refs,
                    )
                existing = connection.execute(
                    "SELECT * FROM facts WHERE scope=? "
                    "AND idempotency_key=?",
                    (scope, idempotency_key),
                ).fetchone()
                if existing is not None:
                    connection.rollback()
                    item = self._fact_from_row(existing)
                    item["deduplicated"] = True
                    return item
                connection.execute(
                    "INSERT INTO facts("
                    "fact_id,scope,subject_entity_id,predicate,"
                    "object_value,object_entity_id,status,trust_level,"
                    "confidence,valid_from,valid_until,source_episode_id,"
                    "source_refs_json,created_at,activated_at,"
                    "idempotency_key,retention_status"
                    ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        fact_id,
                        scope,
                        subject["entity_id"],
                        predicate,
                        object_value,
                        obj["entity_id"] if obj else None,
                        "candidate",
                        trust_level,
                        confidence,
                        normalize_time(valid_from) if valid_from else "",
                        normalize_time(valid_until) if valid_until else "",
                        str(source_episode_id or ""),
                        self._json(source_refs),
                        now,
                        None,
                        idempotency_key,
                        "active",
                    ),
                )
                connection.execute(
                    "INSERT INTO fact_fts("
                    "fact_id,predicate,object_value"
                    ") VALUES(?,?,?)",
                    (fact_id, predicate, object_value),
                )
                self._record_event(
                    connection,
                    scope=scope,
                    kind="candidate.write",
                    status="succeeded",
                    details={
                        "fact_id": fact_id,
                        "redacted": bool(
                            refs_redacted
                            or subject_redacted
                            or predicate_redacted
                            or object_redacted
                            or object_name_redacted
                        ),
                    },
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
            row = connection.execute(
                "SELECT * FROM facts WHERE fact_id=?",
                (fact_id,),
            ).fetchone()
        item = self._fact_from_row(row)
        item["subject_entity_id"] = subject["entity_id"]
        item["object_entity_id"] = obj["entity_id"] if obj else None
        item["deduplicated"] = False
        return item

    def list_facts(
        self,
        *,
        scope,
        statuses=None,
        query="",
        limit=20,
    ):
        scope = normalize_scope(scope)
        normalized_statuses = []
        for value in statuses or ():
            status = str(value or "").strip().lower()
            if status not in FACT_STATUSES:
                raise MemoryError(
                    "fact_status_invalid",
                    "事实状态未登记",
                )
            normalized_statuses.append(status)
        limit = max(1, min(int(limit or 20), 100))
        clauses = [
            "f.scope=?",
            "f.retention_status='active'",
        ]
        values = [scope]
        if normalized_statuses:
            clauses.append(
                "f.status IN ("
                + ",".join("?" for _ in normalized_statuses)
                + ")"
            )
            values.extend(normalized_statuses)
        query = str(query or "").strip()
        match_reason = "recent"
        with self._lock, closing(self._connect()) as connection:
            rows = []
            if query:
                fts = self._fts_query(query)
                if fts:
                    try:
                        rows = connection.execute(
                            "SELECT f.*, bm25(fact_fts) AS rank "
                            "FROM fact_fts JOIN facts f "
                            "ON f.fact_id=fact_fts.fact_id "
                            "WHERE fact_fts MATCH ? AND "
                            + " AND ".join(clauses)
                            + " ORDER BY rank ASC LIMIT ?",
                            [fts, *values, limit],
                        ).fetchall()
                        if rows:
                            match_reason = "bm25"
                    except sqlite3.OperationalError:
                        rows = []
                if not rows:
                    pattern = "%" + query + "%"
                    rows = connection.execute(
                        "SELECT f.*, 0.0 AS rank FROM facts f "
                        "WHERE "
                        + " AND ".join(clauses)
                        + " AND (f.predicate LIKE ? "
                        "OR f.object_value LIKE ?) "
                        "ORDER BY f.created_at DESC LIMIT ?",
                        [*values, pattern, pattern, limit],
                    ).fetchall()
                    match_reason = "phrase"
            else:
                rows = connection.execute(
                    "SELECT f.*, 0.0 AS rank FROM facts f WHERE "
                    + " AND ".join(clauses)
                    + " ORDER BY f.created_at DESC LIMIT ?",
                    [*values, limit],
                ).fetchall()
        result = []
        for row in rows:
            item = self._fact_from_row(row)
            item["score"] = round(
                max(0.0, -float(row["rank"] or 0.0)),
                6,
            )
            item["match_reason"] = match_reason
            result.append(item)
        return result

    def find_entities(
        self,
        *,
        scope,
        query="",
        limit=10,
    ):
        scope = normalize_scope(scope)
        limit = max(1, min(int(limit or 10), 50))
        query = str(query or "").strip()
        with self._lock, closing(self._connect()) as connection:
            if query:
                pattern = "%" + query + "%"
                rows = connection.execute(
                    "SELECT * FROM entities WHERE scope=? "
                    "AND (canonical_name LIKE ? OR aliases_json LIKE ?) "
                    "ORDER BY updated_at DESC LIMIT ?",
                    (scope, pattern, pattern, limit),
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT * FROM entities WHERE scope=? "
                    "ORDER BY updated_at DESC LIMIT ?",
                    (scope, limit),
                ).fetchall()
        return [{
            "entity_id": row["entity_id"],
            "entity_type": row["entity_type"],
            "name": row["canonical_name"],
            "aliases": self._loads(row["aliases_json"], []),
            "source_refs": self._loads(
                row["source_refs_json"],
                [],
            ),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        } for row in rows]

    def link_entities(
        self,
        *,
        scope,
        from_entity_id,
        relation_type,
        to_entity_id,
        source_refs=None,
        trust_level="model_generated",
        confidence=0.5,
    ):
        scope = normalize_scope(scope)
        source_refs, refs_redacted = redact_memory_value(
            normalize_source_refs(source_refs)
        )
        if not source_refs:
            raise MemoryError(
                "source_refs_required",
                "实体关系必须提供来源",
            )
        relation_type, relation_redacted = redact_memory_text(
            relation_type
        )
        relation_type = relation_type.strip()
        if not relation_type:
            raise MemoryError(
                "relation_type_required",
                "关系类型不能为空",
            )
        idempotency_key = stable_hash({
            "from": str(from_entity_id or ""),
            "relation": relation_type.lower(),
            "to": str(to_entity_id or ""),
        })
        relation_id = stable_id("rel_", scope, idempotency_key)
        now = utc_now()
        with self._lock, closing(self._connect()) as connection:
            endpoints = connection.execute(
                "SELECT entity_id FROM entities "
                "WHERE scope=? AND entity_id IN (?,?)",
                (scope, from_entity_id, to_entity_id),
            ).fetchall()
            if len(endpoints) != 2:
                raise MemoryError(
                    "relation_entity_invalid",
                    "关系两端实体不存在或作用域不一致",
                )
            existing = connection.execute(
                "SELECT * FROM entity_relations "
                "WHERE scope=? AND idempotency_key=?",
                (scope, idempotency_key),
            ).fetchone()
            if existing is not None:
                item = dict(existing)
                item["source_refs"] = self._loads(
                    item.pop("source_refs_json"),
                    [],
                )
                item["deduplicated"] = True
                return item
            connection.execute(
                "INSERT INTO entity_relations("
                "relation_id,scope,from_entity_id,relation_type,"
                "to_entity_id,status,trust_level,confidence,"
                "source_episode_id,source_refs_json,created_at,"
                "activated_at,idempotency_key,retention_status"
                ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    relation_id,
                    scope,
                    str(from_entity_id),
                    relation_type,
                    str(to_entity_id),
                    "candidate",
                    normalize_trust(
                        trust_level,
                        default="model_generated",
                    ),
                    max(0.0, min(float(confidence or 0.0), 1.0)),
                    "",
                    self._json(source_refs),
                    now,
                    None,
                    idempotency_key,
                    "active",
                ),
            )
            self._record_event(
                connection,
                scope=scope,
                kind="relation.write",
                status="succeeded",
                details={
                    "relation_id": relation_id,
                    "redacted": bool(
                        refs_redacted or relation_redacted
                    ),
                },
            )
            connection.commit()
            row = connection.execute(
                "SELECT * FROM entity_relations "
                "WHERE relation_id=?",
                (relation_id,),
            ).fetchone()
        item = dict(row)
        item["source_refs"] = self._loads(
            item.pop("source_refs_json"),
            [],
        )
        item["deduplicated"] = False
        return item

    def graph_neighborhood(
        self,
        *,
        scope,
        entity_id="",
        entity_name="",
        max_hops=2,
        max_nodes=20,
        max_edges=30,
    ):
        scope = normalize_scope(scope)
        max_hops = max(0, min(int(max_hops or 1), 2))
        max_nodes = max(1, min(int(max_nodes or 20), 100))
        max_edges = max(0, min(int(max_edges or 30), 200))
        with self._lock, closing(self._connect()) as connection:
            if entity_id:
                start = connection.execute(
                    "SELECT * FROM entities "
                    "WHERE scope=? AND entity_id=?",
                    (scope, str(entity_id)),
                ).fetchone()
            else:
                start = connection.execute(
                    "SELECT * FROM entities "
                    "WHERE scope=? AND canonical_name=? "
                    "ORDER BY created_at LIMIT 1",
                    (scope, str(entity_name or "").strip()),
                ).fetchone()
            if start is None:
                return {
                    "ok": True,
                    "nodes": [],
                    "edges": [],
                    "truncated": False,
                }
            nodes = {}
            edges = {}
            queue = deque([(start["entity_id"], 0)])
            visited_depth = {start["entity_id"]: 0}
            truncated = False
            while queue:
                current_id, depth = queue.popleft()
                entity = connection.execute(
                    "SELECT * FROM entities WHERE entity_id=?",
                    (current_id,),
                ).fetchone()
                if entity is not None and current_id not in nodes:
                    if len(nodes) >= max_nodes:
                        truncated = True
                        break
                    nodes[current_id] = {
                        "entity_id": current_id,
                        "entity_type": entity["entity_type"],
                        "name": entity["canonical_name"],
                        "source_refs": self._loads(
                            entity["source_refs_json"],
                            [],
                        ),
                    }
                if depth >= max_hops:
                    continue
                relation_rows = connection.execute(
                    "SELECT * FROM entity_relations "
                    "WHERE scope=? AND retention_status='active' "
                    "AND (from_entity_id=? OR to_entity_id=?) "
                    "ORDER BY created_at DESC LIMIT ?",
                    (scope, current_id, current_id, max_edges * 2),
                ).fetchall()
                fact_rows = connection.execute(
                    "SELECT * FROM facts "
                    "WHERE scope=? AND retention_status='active' "
                    "AND object_entity_id IS NOT NULL "
                    "AND (subject_entity_id=? OR object_entity_id=?) "
                    "ORDER BY created_at DESC LIMIT ?",
                    (scope, current_id, current_id, max_edges * 2),
                ).fetchall()
                candidates = []
                for row in relation_rows:
                    other = (
                        row["to_entity_id"]
                        if row["from_entity_id"] == current_id
                        else row["from_entity_id"]
                    )
                    candidates.append({
                        "edge_id": row["relation_id"],
                        "edge_type": "relation",
                        "from_entity_id": row["from_entity_id"],
                        "to_entity_id": row["to_entity_id"],
                        "relation_type": row["relation_type"],
                        "status": row["status"],
                        "trust_level": row["trust_level"],
                        "source_refs": self._loads(
                            row["source_refs_json"],
                            [],
                        ),
                        "other": other,
                    })
                for row in fact_rows:
                    other = (
                        row["object_entity_id"]
                        if row["subject_entity_id"] == current_id
                        else row["subject_entity_id"]
                    )
                    candidates.append({
                        "edge_id": row["fact_id"],
                        "edge_type": "fact",
                        "from_entity_id": row["subject_entity_id"],
                        "to_entity_id": row["object_entity_id"],
                        "relation_type": row["predicate"],
                        "status": row["status"],
                        "trust_level": row["trust_level"],
                        "source_refs": self._loads(
                            row["source_refs_json"],
                            [],
                        ),
                        "other": other,
                    })
                for edge in candidates:
                    if len(edges) >= max_edges:
                        truncated = True
                        break
                    edge_id = edge["edge_id"]
                    edge.pop("other", None)
                    edges.setdefault(edge_id, edge)
                    other = (
                        edge["from_entity_id"]
                        if edge["from_entity_id"] != current_id
                        else edge["to_entity_id"]
                    )
                    next_depth = depth + 1
                    if (
                        other
                        and next_depth <= max_hops
                        and (
                            other not in visited_depth
                            or visited_depth[other] > next_depth
                        )
                    ):
                        visited_depth[other] = next_depth
                        queue.append((other, next_depth))
                if len(edges) >= max_edges:
                    truncated = True
                    break
            edge_refs = {}
            for edge in edges.values():
                edge_refs.setdefault(edge["from_entity_id"], []).extend(
                    edge["source_refs"]
                )
                edge_refs.setdefault(edge["to_entity_id"], []).extend(
                    edge["source_refs"]
                )
            for entity_id_value, node in nodes.items():
                if not node["source_refs"]:
                    node["source_refs"] = list(dict.fromkeys(
                        edge_refs.get(entity_id_value, [])
                    ))
        return {
            "ok": True,
            "nodes": list(nodes.values()),
            "edges": list(edges.values()),
            "truncated": truncated,
            "max_hops": max_hops,
        }

    def update_working_state(
        self,
        *,
        scope,
        session_id,
        status,
        checkpoint=None,
        task_id="",
        conversation_id="",
        run_id="",
        pending_action=None,
        expected_version=None,
    ):
        scope = normalize_scope(scope)
        session_id = str(session_id or "").strip()
        task_id = str(task_id or "").strip()
        if not session_id:
            raise MemoryError("session_id_required", "会话ID不能为空")
        status = str(status or "").strip()
        if not status:
            raise MemoryError("working_status_required", "工作状态不能为空")
        checkpoint, checkpoint_redacted = redact_memory_value(
            dict(checkpoint or {})
        )
        pending_action, action_redacted = redact_memory_value(
            dict(pending_action or {})
        )
        now = utc_now()
        with self._lock, closing(self._connect()) as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                current = connection.execute(
                    "SELECT * FROM working_states "
                    "WHERE scope=? AND session_id=? AND task_id=?",
                    (scope, session_id, task_id),
                ).fetchone()
                current_version = (
                    int(current["version"]) if current is not None else 0
                )
                if (
                    expected_version is not None
                    and int(expected_version) != current_version
                ):
                    raise MemoryError(
                        "working_state_conflict",
                        "工作记忆版本冲突",
                        {"current_version": current_version},
                    )
                version = current_version + 1
                if current is None:
                    connection.execute(
                        "INSERT INTO working_states("
                        "scope,session_id,task_id,conversation_id,"
                        "run_id,status,checkpoint_json,"
                        "pending_action_json,version,updated_at,"
                        "recorded_at"
                        ") VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            scope,
                            session_id,
                            task_id,
                            str(conversation_id or ""),
                            str(run_id or ""),
                            status,
                            self._json(checkpoint),
                            self._json(pending_action),
                            version,
                            now,
                            now,
                        ),
                    )
                else:
                    connection.execute(
                        "UPDATE working_states SET "
                        "conversation_id=?,run_id=?,status=?,"
                        "checkpoint_json=?,pending_action_json=?,"
                        "version=?,updated_at=? WHERE scope=? "
                        "AND session_id=? AND task_id=?",
                        (
                            str(conversation_id or ""),
                            str(run_id or ""),
                            status,
                            self._json(checkpoint),
                            self._json(pending_action),
                            version,
                            now,
                            scope,
                            session_id,
                            task_id,
                        ),
                    )
                self._record_event(
                    connection,
                    scope=scope,
                    kind="working_state.update",
                    status="succeeded",
                    details={
                        "session_id": session_id,
                        "task_id": task_id,
                        "version": version,
                        "redacted": (
                            checkpoint_redacted or action_redacted
                        ),
                    },
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return {
            "ok": True,
            "scope": scope,
            "session_id": session_id,
            "task_id": task_id,
            "conversation_id": str(conversation_id or ""),
            "run_id": str(run_id or ""),
            "status": status,
            "checkpoint": checkpoint,
            "pending_action": pending_action,
            "version": version,
            "updated_at": now,
        }

    def _working_state_from_row(self, row):
        item = dict(row)
        item["checkpoint"] = self._loads(
            item.pop("checkpoint_json", "{}"),
            {},
        )
        item["pending_action"] = self._loads(
            item.pop("pending_action_json", "{}"),
            {},
        )
        item["version"] = int(item.get("version") or 1)
        return item

    def recover_session(
        self,
        *,
        scope,
        session_id="",
        conversation_id="",
        limit=10,
    ):
        scope = normalize_scope(scope)
        session_id = str(session_id or "").strip()
        conversation_id = str(conversation_id or "").strip()
        if not session_id and not conversation_id:
            raise MemoryError(
                "recovery_key_required",
                "会话ID或对话ID至少提供一个",
            )
        limit = max(1, min(int(limit or 10), 50))
        with self._lock, closing(self._connect()) as connection:
            clauses = ["scope=?"]
            values = [scope]
            if session_id:
                clauses.append("session_id=?")
                values.append(session_id)
            elif conversation_id:
                clauses.append("conversation_id=?")
                values.append(conversation_id)
            state_row = connection.execute(
                "SELECT * FROM working_states WHERE "
                + " AND ".join(clauses)
                + " ORDER BY updated_at DESC LIMIT 1",
                values,
            ).fetchone()
            episode_clauses = ["scope=?", "retention_status='active'"]
            episode_values = [scope]
            if conversation_id:
                episode_clauses.append(
                    "(conversation_id=? OR session_id=?)"
                )
                episode_values.extend([conversation_id, session_id])
            else:
                episode_clauses.append("session_id=?")
                episode_values.append(session_id)
            episode_values.append(limit)
            episode_rows = connection.execute(
                "SELECT * FROM episodes WHERE "
                + " AND ".join(episode_clauses)
                + " ORDER BY recorded_at DESC LIMIT ?",
                episode_values,
            ).fetchall()
            self._record_event(
                connection,
                scope=scope,
                kind="recover_session",
                status="succeeded" if state_row else "empty",
                details={
                    "session_id": session_id,
                    "conversation_id": conversation_id,
                    "episode_count": len(episode_rows),
                },
            )
            connection.commit()
        return {
            "ok": True,
            "scope": scope,
            "session_id": session_id,
            "conversation_id": conversation_id,
            "recovered": state_row is not None,
            "working_state": (
                self._working_state_from_row(state_row)
                if state_row is not None
                else {}
            ),
            "recent_episodes": [
                self._episode_from_row(row) for row in episode_rows
            ],
            "observed_at": utc_now(),
        }

    def request_forget(
        self,
        *,
        scope,
        target_type,
        target_id,
        reason,
        source_refs=None,
    ):
        scope = normalize_scope(scope)
        target_type = str(target_type or "").strip().lower()
        target_id = str(target_id or "").strip()
        if target_type not in {"episode", "fact", "relation"}:
            raise MemoryError(
                "forget_target_invalid",
                "遗忘目标类型未登记",
            )
        if not target_id:
            raise MemoryError(
                "forget_target_required",
                "遗忘目标ID不能为空",
            )
        refs, refs_redacted = redact_memory_value(
            normalize_source_refs(source_refs)
        )
        reason, reason_redacted = redact_memory_text(reason)
        request_id = stable_id(
            "forget_",
            scope,
            target_type,
            target_id,
        )
        now = utc_now()
        with self._lock, closing(self._connect()) as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                if target_type == "episode":
                    row = connection.execute(
                        "SELECT retention_status FROM episodes "
                        "WHERE scope=? AND episode_id=?",
                        (scope, target_id),
                    ).fetchone()
                    if row is None:
                        raise MemoryError(
                            "forget_target_not_found",
                            "遗忘目标不存在",
                        )
                    connection.execute(
                        "UPDATE episodes SET retention_status='suppressed' "
                        "WHERE scope=? AND episode_id=?",
                        (scope, target_id),
                    )
                elif target_type == "fact":
                    row = connection.execute(
                        "SELECT retention_status FROM facts "
                        "WHERE scope=? AND fact_id=?",
                        (scope, target_id),
                    ).fetchone()
                    if row is None:
                        raise MemoryError(
                            "forget_target_not_found",
                            "遗忘目标不存在",
                        )
                    connection.execute(
                        "UPDATE facts SET retention_status='suppressed',"
                        "status='suppressed' "
                        "WHERE scope=? AND fact_id=?",
                        (scope, target_id),
                    )
                else:
                    row = connection.execute(
                        "SELECT retention_status FROM entity_relations "
                        "WHERE scope=? AND relation_id=?",
                        (scope, target_id),
                    ).fetchone()
                    if row is None:
                        raise MemoryError(
                            "forget_target_not_found",
                            "遗忘目标不存在",
                        )
                    connection.execute(
                        "UPDATE entity_relations SET "
                        "retention_status='suppressed',"
                        "status='suppressed' "
                        "WHERE scope=? AND relation_id=?",
                        (scope, target_id),
                    )
                connection.execute(
                    "INSERT OR IGNORE INTO forget_requests("
                    "request_id,scope,target_type,target_id,reason,"
                    "status,source_refs_json,created_at"
                    ") VALUES(?,?,?,?,?,?,?,?)",
                    (
                        request_id,
                        scope,
                        target_type,
                        target_id,
                        str(reason or "")[:1000],
                        "requested",
                        self._json(refs),
                        now,
                    ),
                )
                self._record_event(
                    connection,
                    scope=scope,
                    kind="forget.request",
                    status="requested",
                    details={
                        "target_type": target_type,
                        "target_id": target_id,
                        "redacted": bool(
                            refs_redacted or reason_redacted
                        ),
                    },
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return {
            "ok": True,
            "request_id": request_id,
            "scope": scope,
            "target_type": target_type,
            "target_id": target_id,
            "status": "requested",
            "physical_delete": False,
            "created_at": now,
        }

    @staticmethod
    def _rate(rows):
        rows = list(rows or ())
        if not rows:
            return None
        succeeded = sum(
            1 for item in rows if item.get("status") == "succeeded"
        )
        return round(succeeded / len(rows) * 100, 1)

    @staticmethod
    def _p95(values):
        rows = sorted(float(item) for item in values if item is not None)
        if not rows:
            return None
        index = max(0, math.ceil(len(rows) * 0.95) - 1)
        return round(rows[index], 3)

    def metrics(self):
        with self._lock, closing(self._connect()) as connection:
            counts = {}
            for table in (
                "episodes",
                "working_states",
                "entities",
                "facts",
                "entity_relations",
                "memory_actions",
                "memory_events",
            ):
                counts[table] = int(
                    connection.execute(
                        f"SELECT COUNT(*) FROM {table}"
                    ).fetchone()[0]
                )
            event_rows = [
                dict(row)
                for row in connection.execute(
                    "SELECT kind,status,duration_ms,details_json "
                    "FROM memory_events"
                )
            ]
            source_refs_missing = int(
                connection.execute(
                    "SELECT "
                    "(SELECT COUNT(*) FROM episodes "
                    " WHERE source_refs_json IN ('','[]','null')) + "
                    "(SELECT COUNT(*) FROM facts "
                    " WHERE source_refs_json IN ('','[]','null'))"
                ).fetchone()[0]
            )
        recovery = [
            item for item in event_rows
            if item["kind"] == "recover_session"
            and item["status"] != "empty"
        ]
        checkpoint = [
            item for item in event_rows
            if item["kind"] == "working_state.update"
        ]
        durations = [
            item["duration_ms"]
            for item in event_rows
            if item.get("duration_ms") is not None
        ]
        redacted_total = 0
        for item in event_rows:
            details = self._loads(item.get("details_json"), {})
            if bool((details or {}).get("redacted")):
                redacted_total += 1
        return {
            "ok": True,
            "counts": counts,
            "recovery_success_rate": self._rate(recovery),
            "checkpoint_restore_success_rate": self._rate(checkpoint),
            "sensitive_redacted_total": redacted_total,
            "deduplicated_total": sum(
                1 for item in event_rows
                if item.get("status") == "deduplicated"
            ),
            "source_refs_missing_total": source_refs_missing,
            "candidate_promotion_confirmed_total": sum(
                1 for item in event_rows
                if item.get("kind") == "candidate.promote.confirmed"
                and item.get("status") == "succeeded"
            ),
            "latency_ms_p95": self._p95(durations),
        }
