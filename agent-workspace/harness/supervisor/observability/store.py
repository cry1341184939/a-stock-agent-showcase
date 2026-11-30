from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from harness.contracts import canonical_json, stable_hash
from ..redaction import redact_value
from .contracts import ObservationEvent, TaskEvaluation


SCHEMA = """
CREATE TABLE IF NOT EXISTS observation_events (
    run_id TEXT NOT NULL,
    sequence INTEGER NOT NULL,
    event_id TEXT NOT NULL,
    event_hash TEXT NOT NULL,
    previous_hash TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY(run_id, sequence),
    UNIQUE(event_id)
);
CREATE TABLE IF NOT EXISTS task_evaluations (
    evaluation_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    label TEXT NOT NULL,
    actor TEXT NOT NULL,
    reason TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS metadata (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


class ObservabilityStore:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def connection(self):
        connection = sqlite3.connect(str(self.path), timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA busy_timeout=5000")
        connection.execute("PRAGMA foreign_keys=ON")
        return connection

    def _read_connection(self):
        connection = sqlite3.connect(
            str(self.path), timeout=10, isolation_level=None,
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout=5000")
        return connection

    def _initialize(self):
        connection = self.connection()
        try:
            connection.executescript(SCHEMA)
            connection.execute(
                "INSERT OR IGNORE INTO metadata(key,value) VALUES(?,?)",
                ("schema_version", "2"),
            )
            self._ensure_append_only(connection)
            connection.commit()
        finally:
            connection.close()

    @staticmethod
    def _ensure_append_only(connection):
        connection.executescript("""
        CREATE TRIGGER IF NOT EXISTS observation_events_no_update
        BEFORE UPDATE ON observation_events BEGIN
            SELECT RAISE(ABORT, 'observation_events_append_only');
        END;
        CREATE TRIGGER IF NOT EXISTS observation_events_no_delete
        BEFORE DELETE ON observation_events BEGIN
            SELECT RAISE(ABORT, 'observation_events_append_only');
        END;
        CREATE TRIGGER IF NOT EXISTS task_evaluations_no_update
        BEFORE UPDATE ON task_evaluations BEGIN
            SELECT RAISE(ABORT, 'task_evaluations_append_only');
        END;
        CREATE TRIGGER IF NOT EXISTS task_evaluations_no_delete
        BEFORE DELETE ON task_evaluations BEGIN
            SELECT RAISE(ABORT, 'task_evaluations_append_only');
        END;
        """)

    def append(self, event):
        if not isinstance(event, ObservationEvent):
            raise TypeError("observation_event_required")
        payload = redact_value(event.to_dict())
        connection = self.connection()
        try:
            existing = connection.execute(
                "SELECT payload_json FROM observation_events WHERE event_id=?",
                (event.event_id,),
            ).fetchone()
            if existing:
                original = json.loads(existing["payload_json"])
                comparable = {
                    key: value
                    for key, value in original.items()
                    if key not in {"sequence", "previous_hash", "event_hash"}
                }
                if comparable != payload:
                    raise ValueError("observation_event_id_conflict")
                return dict(payload)
            latest = connection.execute(
                "SELECT sequence,event_hash FROM observation_events "
                "WHERE run_id=? ORDER BY sequence DESC LIMIT 1",
                (event.run_id,),
            ).fetchone()
            sequence = int(latest["sequence"] if latest else 0) + 1
            previous_hash = str(latest["event_hash"] if latest else "")
            payload.update({
                "sequence": sequence,
                "previous_hash": previous_hash,
            })
            payload["event_hash"] = stable_hash(payload)
            connection.execute(
                "INSERT INTO observation_events(run_id,sequence,event_id,"
                "event_hash,previous_hash,payload_json,created_at) "
                "VALUES(?,?,?,?,?,?,datetime('now'))",
                (
                    event.run_id,
                    sequence,
                    event.event_id,
                    payload["event_hash"],
                    previous_hash,
                    canonical_json(payload),
                ),
            )
            connection.commit()
            return dict(payload)
        finally:
            connection.close()

    def add_evaluation(self, evaluation):
        if not isinstance(evaluation, TaskEvaluation):
            raise TypeError("task_evaluation_required")
        payload = redact_value(evaluation.to_dict())
        connection = self.connection()
        try:
            connection.execute(
                "INSERT OR IGNORE INTO task_evaluations(evaluation_id,run_id,"
                "label,actor,reason,payload_json,created_at) VALUES(?,?,?,?,?,?,?)",
                (
                    evaluation.evaluation_id,
                    evaluation.run_id,
                    evaluation.label,
                    evaluation.actor,
                    evaluation.reason,
                    canonical_json(payload),
                    payload["created_at"],
                ),
            )
            connection.commit()
            return payload
        finally:
            connection.close()

    @staticmethod
    def _read(connection, sql, parameters=()):
        cursor = connection.execute(sql, parameters)
        try:
            rows = cursor.fetchall()
        finally:
            cursor.close()
        return [json.loads(row["payload_json"]) for row in rows]

    def events(self, run_id=None, limit=10000):
        limit = max(1, min(int(limit or 10000), 100000))
        connection = self._read_connection()
        try:
            if run_id:
                return self._read(
                    connection,
                    "SELECT payload_json FROM observation_events WHERE run_id=? "
                    "ORDER BY sequence ASC LIMIT ?",
                    (str(run_id), limit),
                )
            return self._read(
                connection,
                "SELECT payload_json FROM observation_events "
                "ORDER BY rowid ASC LIMIT ?",
                (limit,),
            )
        finally:
            connection.close()

    def evaluations(self, run_id=None):
        connection = self._read_connection()
        try:
            if run_id:
                return self._read(
                    connection,
                    "SELECT payload_json FROM task_evaluations WHERE run_id=? "
                    "ORDER BY created_at ASC",
                    (str(run_id),),
                )
            return self._read(
                connection,
                "SELECT payload_json FROM task_evaluations ORDER BY created_at ASC",
            )
        finally:
            connection.close()

    def health(self):
        connection = self._read_connection()
        try:
            return {
                "ok": connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok",
                "quick_check": connection.execute("PRAGMA quick_check").fetchone()[0],
                "journal_mode": connection.execute("PRAGMA journal_mode").fetchone()[0],
                "events": connection.execute(
                    "SELECT count(*) FROM observation_events"
                ).fetchone()[0],
                "evaluations": connection.execute(
                    "SELECT count(*) FROM task_evaluations"
                ).fetchone()[0],
                "path": str(self.path),
            }
        finally:
            connection.close()

    def append_only_evidence(self):
        connection = self._read_connection()
        try:
            cursor = connection.execute(
                "SELECT sql FROM sqlite_master WHERE name=?",
                ("observation_events_no_update",),
            )
            row = cursor.fetchone()
            cursor.close()
            return {
                "integrity": connection.execute("PRAGMA integrity_check").fetchone()[0],
                "trigger": str(row[0] if row else ""),
            }
        finally:
            connection.close()


__all__ = ["ObservabilityStore"]
