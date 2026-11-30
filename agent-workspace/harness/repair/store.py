from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from .contracts import (
    new_incident,
    transition_incident,
    validate_frozen_bundle,
)


CATEGORY_TABLES = {
    "approvals": "action_approvals",
    "write_jobs": "write_jobs",
}
COUNT_TABLES = {
    "incidents",
    "incident_events",
    "observations",
    "tool_calls",
    "repair_bundles",
    "verification_runs",
    "action_approvals",
    "write_jobs",
    "execution_steps",
    "rollback_runs",
}
TERMINAL_INCIDENT_STATES = {
    "resolved",
    "cancelled",
    "expired",
    "failed",
    "rejected",
}


def _now_text() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _json_text(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )


def _json_value(value: Any, default: Any) -> Any:
    try:
        parsed = json.loads(str(value or ""))
        return parsed
    except Exception:
        return default


def _normalize_evidence(value: Any) -> list[dict]:
    if isinstance(value, dict):
        return [dict(value)]
    if isinstance(value, list):
        return [
            dict(item)
            for item in value
            if isinstance(item, dict)
        ]
    return []


class RepairStore:
    def __init__(self, path):
        self.path = Path(path).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init()

    def _conn(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            self.path,
            timeout=8,
            isolation_level=None,
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout=8000")
        connection.execute("PRAGMA foreign_keys=ON")
        return connection

    def _init(self) -> None:
        with self._lock:
            connection = self._conn()
            try:
                connection.execute("PRAGMA journal_mode=WAL")
                connection.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS schema_meta(
                        key TEXT PRIMARY KEY,
                        value TEXT NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS incidents(
                        incident_id TEXT PRIMARY KEY,
                        fingerprint TEXT NOT NULL UNIQUE,
                        symptom TEXT NOT NULL,
                        scope TEXT NOT NULL,
                        severity TEXT NOT NULL,
                        status TEXT NOT NULL,
                        payload_json TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS incident_events(
                        event_id TEXT PRIMARY KEY,
                        incident_id TEXT NOT NULL,
                        event_type TEXT NOT NULL,
                        payload_json TEXT NOT NULL,
                        created_at TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_incident_events
                        ON incident_events(incident_id, created_at);
                    CREATE TABLE IF NOT EXISTS observations(
                        observation_id TEXT PRIMARY KEY,
                        fingerprint TEXT NOT NULL,
                        check_id TEXT NOT NULL,
                        severity TEXT NOT NULL,
                        payload_json TEXT NOT NULL,
                        created_at TEXT NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS tool_calls(
                        trace_id TEXT PRIMARY KEY,
                        incident_id TEXT NOT NULL,
                        tool_name TEXT NOT NULL,
                        payload_json TEXT NOT NULL,
                        created_at TEXT NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS repair_bundles(
                        repair_bundle_id TEXT PRIMARY KEY,
                        incident_id TEXT NOT NULL,
                        action_id TEXT NOT NULL UNIQUE,
                        bundle_sha256 TEXT NOT NULL UNIQUE,
                        payload_json TEXT NOT NULL,
                        created_at TEXT NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS verification_runs(
                        verification_id TEXT PRIMARY KEY,
                        bundle_sha256 TEXT NOT NULL,
                        verdict TEXT NOT NULL,
                        payload_json TEXT NOT NULL,
                        created_at TEXT NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS action_approvals(
                        item_id TEXT PRIMARY KEY,
                        payload_json TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS write_jobs(
                        item_id TEXT PRIMARY KEY,
                        idempotency_key TEXT NOT NULL UNIQUE,
                        payload_json TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS execution_steps(
                        row_id INTEGER PRIMARY KEY AUTOINCREMENT,
                        job_id TEXT NOT NULL,
                        step_id TEXT NOT NULL,
                        payload_json TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        UNIQUE(job_id, step_id)
                    );
                    CREATE TABLE IF NOT EXISTS rollback_runs(
                        run_id TEXT PRIMARY KEY,
                        payload_json TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );
                    """
                )
                connection.execute(
                    "INSERT OR REPLACE INTO schema_meta(key,value) "
                    "VALUES('schema_version','1')"
                )
            finally:
                connection.close()

    def _decode_incident(self, row) -> dict:
        payload = _json_value(row["payload_json"], {})
        return {
            **payload,
            "incident_id": row["incident_id"],
            "fingerprint": row["fingerprint"],
            "symptom": row["symptom"],
            "scope": row["scope"],
            "severity": row["severity"],
            "status": row["status"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def _append_event(
        self,
        connection,
        incident_id,
        event_type,
        payload,
        now,
    ) -> None:
        connection.execute(
            "INSERT INTO incident_events("
            "event_id,incident_id,event_type,payload_json,created_at) "
            "VALUES(?,?,?,?,?)",
            (
                "event_" + uuid.uuid4().hex,
                incident_id,
                event_type,
                _json_text(payload),
                now,
            ),
        )

    def upsert_incident(
        self,
        *,
        fingerprint,
        symptom,
        scope="service:unknown",
        severity="warning",
        evidence=None,
        incident=None,
    ) -> dict:
        now = _now_text()
        record = (
            dict(incident)
            if isinstance(incident, dict)
            else new_incident(
                symptom=symptom,
                scope=scope,
                fingerprint=str(fingerprint or ""),
                severity=severity,
                now=now,
            )
        )
        record["fingerprint"] = str(fingerprint or record["fingerprint"])
        record["symptom"] = str(symptom or record["symptom"])
        record["scope"] = str(scope or record["scope"])
        record["severity"] = str(severity or record["severity"])
        evidence_items = _normalize_evidence(evidence)
        if evidence_items:
            record["evidence"] = [
                *(record.get("evidence") or []),
                *evidence_items,
            ]
        incident_id = str(record["incident_id"])
        with self._lock:
            connection = self._conn()
            try:
                connection.execute("BEGIN IMMEDIATE")
                existing = connection.execute(
                    "SELECT * FROM incidents WHERE fingerprint=?",
                    (record["fingerprint"],),
                ).fetchone()
                if existing:
                    decoded = self._decode_incident(existing)
                    if decoded["status"] in TERMINAL_INCIDENT_STATES:
                        recurrence = new_incident(
                            symptom=record["symptom"],
                            scope=record["scope"],
                            fingerprint=(
                                record["fingerprint"]
                                + ":recurrence:"
                                + now
                            ),
                            severity=record["severity"],
                            now=now,
                        )
                        recurrence["recurrence_of"] = decoded["incident_id"]
                        if evidence_items:
                            recurrence["evidence"] = evidence_items
                        connection.execute(
                            "INSERT INTO incidents("
                            "incident_id,fingerprint,symptom,scope,severity,"
                            "status,payload_json,created_at,updated_at) "
                            "VALUES(?,?,?,?,?,?,?,?,?)",
                            (
                                recurrence["incident_id"],
                                recurrence["fingerprint"],
                                recurrence["symptom"],
                                recurrence["scope"],
                                recurrence["severity"],
                                recurrence["status"],
                                _json_text(recurrence),
                                recurrence["created_at"],
                                now,
                            ),
                        )
                        self._append_event(
                            connection,
                            recurrence["incident_id"],
                            "created",
                            recurrence,
                            now,
                        )
                        connection.commit()
                        return recurrence
                    if evidence_items:
                        merged = {
                            **decoded,
                            "evidence": record["evidence"],
                            "updated_at": now,
                        }
                        connection.execute(
                            "UPDATE incidents SET payload_json=?,updated_at=? "
                            "WHERE incident_id=?",
                            (
                                _json_text(merged),
                                now,
                                decoded["incident_id"],
                            ),
                        )
                        self._append_event(
                            connection,
                            decoded["incident_id"],
                            "evidence_added",
                            {"evidence": evidence_items},
                            now,
                        )
                        decoded = {**merged}
                    connection.commit()
                    return decoded
                connection.execute(
                    "INSERT INTO incidents("
                    "incident_id,fingerprint,symptom,scope,severity,status,"
                    "payload_json,created_at,updated_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?)",
                    (
                        incident_id,
                        record["fingerprint"],
                        record["symptom"],
                        record["scope"],
                        record["severity"],
                        record["status"],
                        _json_text(record),
                        record.get("created_at") or now,
                        now,
                    ),
                )
                self._append_event(
                    connection,
                    incident_id,
                    "created",
                    record,
                    now,
                )
                connection.commit()
                return record
            except Exception:
                connection.rollback()
                raise
            finally:
                connection.close()

    def get_incident(self, incident_id) -> dict:
        connection = self._conn()
        try:
            row = connection.execute(
                "SELECT * FROM incidents WHERE incident_id=?",
                (str(incident_id),),
            ).fetchone()
        finally:
            connection.close()
        if not row:
            raise KeyError("incident_not_found")
        return self._decode_incident(row)

    def list_incidents(self, status="") -> list[dict]:
        connection = self._conn()
        try:
            if status:
                rows = connection.execute(
                    "SELECT * FROM incidents WHERE status=? "
                    "ORDER BY updated_at DESC",
                    (str(status),),
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT * FROM incidents ORDER BY updated_at DESC"
                ).fetchall()
        finally:
            connection.close()
        return [self._decode_incident(row) for row in rows]

    def transition(
        self,
        incident_id,
        target,
        *,
        evidence_patch=None,
    ) -> dict:
        now = _now_text()
        with self._lock:
            connection = self._conn()
            try:
                connection.execute("BEGIN IMMEDIATE")
                row = connection.execute(
                    "SELECT * FROM incidents WHERE incident_id=?",
                    (str(incident_id),),
                ).fetchone()
                if not row:
                    raise KeyError("incident_not_found")
                current = self._decode_incident(row)
                updated = transition_incident(current, target, now=now)
                if evidence_patch:
                    updated["evidence"] = [
                        *(updated.get("evidence") or []),
                        dict(evidence_patch),
                    ]
                connection.execute(
                    "UPDATE incidents SET status=?,payload_json=?,"
                    "updated_at=? WHERE incident_id=?",
                    (
                        updated["status"],
                        _json_text(updated),
                        now,
                        str(incident_id),
                    ),
                )
                self._append_event(
                    connection,
                    str(incident_id),
                    "status_changed",
                    {
                        "from": current["status"],
                        "to": updated["status"],
                        "evidence": evidence_patch or {},
                    },
                    now,
                )
                connection.commit()
                return updated
            except Exception:
                connection.rollback()
                raise
            finally:
                connection.close()

    def events(self, incident_id) -> list[dict]:
        connection = self._conn()
        try:
            rows = connection.execute(
                "SELECT * FROM incident_events WHERE incident_id=? "
                "ORDER BY created_at,rowid",
                (str(incident_id),),
            ).fetchall()
        finally:
            connection.close()
        return [
            {
                "event_id": row["event_id"],
                "incident_id": row["incident_id"],
                "event_type": row["event_type"],
                "payload": _json_value(row["payload_json"], {}),
                "created_at": row["created_at"],
            }
            for row in rows
        ]

    def save_observation(self, observation: dict) -> dict:
        payload = dict(observation)
        observation_id = str(
            payload.get("observation_id")
            or "obs_" + uuid.uuid4().hex
        )
        payload["observation_id"] = observation_id
        now = _now_text()
        with self._lock:
            connection = self._conn()
            try:
                connection.execute(
                    "INSERT OR IGNORE INTO observations("
                    "observation_id,fingerprint,check_id,severity,"
                    "payload_json,created_at) VALUES(?,?,?,?,?,?)",
                    (
                        observation_id,
                        str(payload.get("incident_fingerprint") or ""),
                        str(payload.get("check_id") or ""),
                        str(payload.get("severity") or "info"),
                        _json_text(payload),
                        str(payload.get("observed_at") or now),
                    ),
                )
            finally:
                connection.close()
        return payload

    def list_observations(self, check_id="") -> list[dict]:
        connection = self._conn()
        try:
            if check_id:
                rows = connection.execute(
                    "SELECT payload_json FROM observations WHERE check_id=? "
                    "ORDER BY created_at DESC",
                    (str(check_id),),
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT payload_json FROM observations "
                    "ORDER BY created_at DESC"
                ).fetchall()
        finally:
            connection.close()
        return [_json_value(row["payload_json"], {}) for row in rows]

    def save_bundle(self, bundle: dict) -> dict:
        validate_frozen_bundle(bundle)
        payload = dict(bundle)
        bundle_id = str(payload["repair_bundle_id"])
        with self._lock:
            connection = self._conn()
            try:
                existing = connection.execute(
                    "SELECT payload_json FROM repair_bundles "
                    "WHERE repair_bundle_id=?",
                    (bundle_id,),
                ).fetchone()
                if existing:
                    current = _json_value(existing["payload_json"], {})
                    if current != payload:
                        raise ValueError("bundle_id_conflict")
                    return current
                connection.execute(
                    "INSERT INTO repair_bundles("
                    "repair_bundle_id,incident_id,action_id,"
                    "bundle_sha256,payload_json,created_at) "
                    "VALUES(?,?,?,?,?,?)",
                    (
                        bundle_id,
                        str(payload.get("incident_id") or ""),
                        str(payload["action_id"]),
                        str(payload["bundle_sha256"]),
                        _json_text(payload),
                        str(payload.get("created_at") or _now_text()),
                    ),
                )
            finally:
                connection.close()
        return payload

    def get_bundle(self, bundle_id) -> dict:
        connection = self._conn()
        try:
            row = connection.execute(
                "SELECT payload_json FROM repair_bundles "
                "WHERE repair_bundle_id=?",
                (str(bundle_id),),
            ).fetchone()
        finally:
            connection.close()
        if not row:
            raise KeyError("repair_bundle_not_found")
        return _json_value(row["payload_json"], {})

    def get_bundle_by_action(self, action_id) -> dict:
        connection = self._conn()
        try:
            row = connection.execute(
                "SELECT payload_json FROM repair_bundles WHERE action_id=?",
                (str(action_id),),
            ).fetchone()
        finally:
            connection.close()
        if not row:
            raise KeyError("repair_bundle_not_found")
        return _json_value(row["payload_json"], {})

    def latest_bundle_for_incident(self, incident_id):
        connection = self._conn()
        try:
            row = connection.execute(
                "SELECT payload_json FROM repair_bundles "
                "WHERE incident_id=? ORDER BY created_at DESC LIMIT 1",
                (str(incident_id),),
            ).fetchone()
        finally:
            connection.close()
        return _json_value(row["payload_json"], {}) if row else None

    def latest_verification(self, bundle_sha256):
        connection = self._conn()
        try:
            row = connection.execute(
                "SELECT payload_json FROM verification_runs "
                "WHERE bundle_sha256=? ORDER BY created_at DESC LIMIT 1",
                (str(bundle_sha256),),
            ).fetchone()
        finally:
            connection.close()
        return _json_value(row["payload_json"], {}) if row else None

    def save_verification(self, verification: dict) -> dict:
        payload = dict(verification)
        verification_id = str(
            payload.get("verification_id")
            or "verify_" + uuid.uuid4().hex
        )
        payload["verification_id"] = verification_id
        connection = self._conn()
        try:
            connection.execute(
                "INSERT OR REPLACE INTO verification_runs("
                "verification_id,bundle_sha256,verdict,payload_json,"
                "created_at) VALUES(?,?,?,?,?)",
                (
                    verification_id,
                    str(payload.get("bundle_sha256") or ""),
                    str(payload.get("verdict") or ""),
                    _json_text(payload),
                    str(payload.get("verified_at") or _now_text()),
                ),
            )
        finally:
            connection.close()
        return payload

    def record_tool_call(self, incident_id, tool_call: dict) -> dict:
        payload = dict(tool_call)
        trace_id = str(
            payload.get("trace_id")
            or "trace_" + uuid.uuid4().hex
        )
        payload["trace_id"] = trace_id
        connection = self._conn()
        try:
            connection.execute(
                "INSERT OR REPLACE INTO tool_calls("
                "trace_id,incident_id,tool_name,payload_json,created_at) "
                "VALUES(?,?,?,?,?)",
                (
                    trace_id,
                    str(incident_id),
                    str(payload.get("tool_name") or ""),
                    _json_text(payload),
                    str(payload.get("created_at") or _now_text()),
                ),
            )
        finally:
            connection.close()
        return payload

    def list_tool_calls(self, incident_id) -> list[dict]:
        connection = self._conn()
        try:
            rows = connection.execute(
                "SELECT payload_json FROM tool_calls WHERE incident_id=? "
                "ORDER BY created_at,rowid",
                (str(incident_id),),
            ).fetchall()
        finally:
            connection.close()
        return [_json_value(row["payload_json"], {}) for row in rows]

    def record_execution_step(self, job_id, step: dict) -> dict:
        payload = dict(step)
        step_id = str(payload.get("step_id") or "")
        if not step_id:
            raise ValueError("step_id_required")
        now = _now_text()
        connection = self._conn()
        try:
            connection.execute(
                "INSERT INTO execution_steps("
                "job_id,step_id,payload_json,created_at,updated_at) "
                "VALUES(?,?,?,?,?) "
                "ON CONFLICT(job_id,step_id) DO UPDATE SET "
                "payload_json=excluded.payload_json,"
                "updated_at=excluded.updated_at",
                (
                    str(job_id),
                    step_id,
                    _json_text(payload),
                    now,
                    now,
                ),
            )
        finally:
            connection.close()
        return payload

    def list_execution_steps(self, job_id) -> list[dict]:
        connection = self._conn()
        try:
            rows = connection.execute(
                "SELECT payload_json FROM execution_steps WHERE job_id=? "
                "ORDER BY row_id",
                (str(job_id),),
            ).fetchall()
        finally:
            connection.close()
        return [_json_value(row["payload_json"], {}) for row in rows]

    def save_rollback_run(self, rollback: dict) -> dict:
        payload = dict(rollback)
        run_id = str(
            payload.get("run_id") or "rollback_" + uuid.uuid4().hex
        )
        payload["run_id"] = run_id
        now = _now_text()
        connection = self._conn()
        try:
            connection.execute(
                "INSERT INTO rollback_runs("
                "run_id,payload_json,created_at,updated_at) "
                "VALUES(?,?,?,?) ON CONFLICT(run_id) DO UPDATE SET "
                "payload_json=excluded.payload_json,"
                "updated_at=excluded.updated_at",
                (run_id, _json_text(payload), now, now),
            )
        finally:
            connection.close()
        return payload

    def save(self, category, item_id, payload):
        table = CATEGORY_TABLES.get(str(category))
        if not table:
            raise ValueError("unsupported_category")
        now = _now_text()
        record = dict(payload or {})
        with self._lock:
            connection = self._conn()
            try:
                if table == "write_jobs":
                    idempotency_key = str(
                        record.get("idempotency_key") or item_id
                    )
                    connection.execute(
                        "INSERT INTO write_jobs("
                        "item_id,idempotency_key,payload_json,created_at,"
                        "updated_at) VALUES(?,?,?,?,?) "
                        "ON CONFLICT(item_id) DO UPDATE SET "
                        "idempotency_key=excluded.idempotency_key,"
                        "payload_json=excluded.payload_json,"
                        "updated_at=excluded.updated_at",
                        (
                            str(item_id),
                            idempotency_key,
                            _json_text(record),
                            now,
                            now,
                        ),
                    )
                else:
                    connection.execute(
                        "INSERT INTO action_approvals("
                        "item_id,payload_json,created_at,updated_at) "
                        "VALUES(?,?,?,?) ON CONFLICT(item_id) DO UPDATE SET "
                        "payload_json=excluded.payload_json,"
                        "updated_at=excluded.updated_at",
                        (str(item_id), _json_text(record), now, now),
                    )
            finally:
                connection.close()
        return record

    def load(self, category, item_id):
        table = CATEGORY_TABLES.get(str(category))
        if not table:
            raise ValueError("unsupported_category")
        connection = self._conn()
        try:
            row = connection.execute(
                "SELECT payload_json FROM {} WHERE item_id=?".format(table),
                (str(item_id),),
            ).fetchone()
        finally:
            connection.close()
        if not row:
            raise KeyError("category_item_not_found")
        return _json_value(row["payload_json"], {})

    def list(self, category):
        table = CATEGORY_TABLES.get(str(category))
        if not table:
            raise ValueError("unsupported_category")
        connection = self._conn()
        try:
            rows = connection.execute(
                "SELECT payload_json FROM {} ORDER BY updated_at DESC".format(
                    table
                )
            ).fetchall()
        finally:
            connection.close()
        return [_json_value(row["payload_json"], {}) for row in rows]

    def mutate(self, category, item_id, updater):
        table = CATEGORY_TABLES.get(str(category))
        if not table:
            raise ValueError("unsupported_category")
        with self._lock:
            connection = self._conn()
            try:
                connection.execute("BEGIN IMMEDIATE")
                row = connection.execute(
                    "SELECT payload_json FROM {} WHERE item_id=?".format(
                        table
                    ),
                    (str(item_id),),
                ).fetchone()
                current = (
                    _json_value(row["payload_json"], {})
                    if row
                    else None
                )
                updated = updater(current)
                if not isinstance(updated, dict):
                    raise ValueError("security_record_invalid")
                now = _now_text()
                if table == "write_jobs":
                    idempotency_key = str(
                        updated.get("idempotency_key") or item_id
                    )
                    connection.execute(
                        "INSERT INTO write_jobs("
                        "item_id,idempotency_key,payload_json,created_at,"
                        "updated_at) VALUES(?,?,?,?,?) "
                        "ON CONFLICT(item_id) DO UPDATE SET "
                        "idempotency_key=excluded.idempotency_key,"
                        "payload_json=excluded.payload_json,"
                        "updated_at=excluded.updated_at",
                        (
                            str(item_id),
                            idempotency_key,
                            _json_text(updated),
                            now,
                            now,
                        ),
                    )
                else:
                    connection.execute(
                        "INSERT INTO action_approvals("
                        "item_id,payload_json,created_at,updated_at) "
                        "VALUES(?,?,?,?) ON CONFLICT(item_id) DO UPDATE SET "
                        "payload_json=excluded.payload_json,"
                        "updated_at=excluded.updated_at",
                        (str(item_id), _json_text(updated), now, now),
                    )
                connection.commit()
                return updated
            except Exception:
                connection.rollback()
                raise
            finally:
                connection.close()

    def count(self, table) -> int:
        table = str(table)
        if table not in COUNT_TABLES:
            raise ValueError("unsupported_table")
        connection = self._conn()
        try:
            return int(
                connection.execute(
                    "SELECT COUNT(*) FROM " + table
                ).fetchone()[0]
            )
        finally:
            connection.close()

    def doctor(self) -> dict:
        connection = self._conn()
        try:
            integrity = str(
                connection.execute("PRAGMA integrity_check").fetchone()[0]
            )
            quick_check = str(
                connection.execute("PRAGMA quick_check").fetchone()[0]
            )
        finally:
            connection.close()
        return {
            "ok": integrity == "ok" and quick_check == "ok",
            "integrity": integrity,
            "quick_check": quick_check,
            "path": str(self.path),
        }


__all__ = ["CATEGORY_TABLES", "RepairStore"]
