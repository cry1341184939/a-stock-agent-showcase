from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime
from pathlib import Path

from harness.contracts import canonical_json, stable_hash

from harness.repair.store import RepairStore
from .release_contracts import (
    MISSION_STATES,
    MissionTransitionError,
    transition_mission,
)


RELEASE_SCHEMA = """
CREATE TABLE IF NOT EXISTS coding_missions (
    mission_id TEXT PRIMARY KEY,
    state TEXT NOT NULL,
    scope_profile TEXT NOT NULL,
    goal TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    version INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS coding_mission_events (
    mission_id TEXT NOT NULL,
    sequence INTEGER NOT NULL,
    event_id TEXT NOT NULL,
    from_state TEXT NOT NULL,
    to_state TEXT NOT NULL,
    event_hash TEXT NOT NULL,
    previous_hash TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY(mission_id, sequence),
    UNIQUE(event_id)
);
CREATE TABLE IF NOT EXISTS coding_artifacts (
    artifact_id TEXT PRIMARY KEY,
    mission_id TEXT NOT NULL,
    artifact_type TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    path TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_coding_missions_state
    ON coding_missions(state, updated_at);
"""


def _now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _json_load(value, default):
    try:
        return json.loads(str(value or ""))
    except Exception:
        return default


class CodingReleaseStore(RepairStore):
    def __init__(self, path):
        super().__init__(path)
        self._initialize_release_tables()

    def _initialize_release_tables(self):
        with self._lock:
            connection = sqlite3.connect(
                str(self.path),
                timeout=8,
                isolation_level=None,
            )
            try:
                connection.row_factory = sqlite3.Row
                connection.execute("PRAGMA journal_mode=WAL")
                connection.executescript(RELEASE_SCHEMA)
                connection.executescript(
                    """
                    CREATE TRIGGER IF NOT EXISTS coding_mission_events_no_update
                    BEFORE UPDATE ON coding_mission_events BEGIN
                        SELECT RAISE(ABORT, 'coding_mission_events_append_only');
                    END;
                    CREATE TRIGGER IF NOT EXISTS coding_mission_events_no_delete
                    BEFORE DELETE ON coding_mission_events BEGIN
                        SELECT RAISE(ABORT, 'coding_mission_events_append_only');
                    END;
                    """
                )
            finally:
                connection.close()

    def _mission_from_row(self, row):
        payload = _json_load(row["payload_json"], {})
        return {
            **payload,
            "mission_id": row["mission_id"],
            "state": row["state"],
            "scope_profile": row["scope_profile"],
            "goal": row["goal"],
            "version": int(row["version"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def _append_mission_event(
        self,
        connection,
        mission_id,
        from_state,
        to_state,
        actor,
        reason,
        payload,
        when,
    ):
        row = connection.execute(
            "SELECT sequence,event_hash FROM coding_mission_events "
            "WHERE mission_id=? ORDER BY sequence DESC LIMIT 1",
            (mission_id,),
        ).fetchone()
        sequence = int(row["sequence"] if row else 0) + 1
        previous_hash = str(row["event_hash"] if row else "")
        event = {
            "event_id": "release_evt_" + uuid.uuid4().hex,
            "mission_id": mission_id,
            "sequence": sequence,
            "from_state": str(from_state or ""),
            "to_state": str(to_state or ""),
            "actor": str(actor or "system"),
            "reason": str(reason or ""),
            "payload": dict(payload or {}),
            "previous_hash": previous_hash,
            "created_at": when,
        }
        event["event_hash"] = stable_hash(event)
        connection.execute(
            "INSERT INTO coding_mission_events("
            "mission_id,sequence,event_id,from_state,to_state,event_hash,"
            "previous_hash,payload_json,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (
                mission_id,
                sequence,
                event["event_id"],
                event["from_state"],
                event["to_state"],
                event["event_hash"],
                previous_hash,
                canonical_json(event),
                when,
            ),
        )
        return event

    def create_mission(self, payload):
        payload = dict(payload or {})
        mission_id = str(payload.get("mission_id") or "").strip()
        if not mission_id:
            raise ValueError("mission_id_required")
        state = str(payload.get("state") or "requested")
        if state != "requested":
            raise ValueError("mission_must_start_requested")
        scope = str(payload.get("scope_profile") or "").strip()
        goal = str(payload.get("goal") or "").strip()
        if not scope or not goal:
            raise ValueError("mission_scope_and_goal_required")
        now = _now()
        data = {
            **payload,
            "mission_id": mission_id,
            "state": state,
            "scope_profile": scope,
            "goal": goal,
            "version": 1,
            "created_at": now,
            "updated_at": now,
        }
        with self._lock:
            connection = sqlite3.connect(
                str(self.path),
                timeout=8,
                isolation_level=None,
            )
            try:
                connection.row_factory = sqlite3.Row
                connection.execute("BEGIN IMMEDIATE")
                existing = connection.execute(
                    "SELECT * FROM coding_missions WHERE mission_id=?",
                    (mission_id,),
                ).fetchone()
                if existing:
                    connection.commit()
                    return self._mission_from_row(existing)
                connection.execute(
                    "INSERT INTO coding_missions("
                    "mission_id,state,scope_profile,goal,payload_json,"
                    "version,created_at,updated_at) "
                    "VALUES(?,?,?,?,?,?,?,?)",
                    (
                        mission_id,
                        state,
                        scope,
                        goal,
                        canonical_json(data),
                        1,
                        now,
                        now,
                    ),
                )
                self._append_mission_event(
                    connection,
                    mission_id,
                    "",
                    state,
                    "system",
                    "mission_created",
                    {},
                    now,
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
            finally:
                connection.close()
        return self.get_mission(mission_id)

    def get_mission(self, mission_id):
        connection = sqlite3.connect(
            str(self.path),
            timeout=8,
            isolation_level=None,
        )
        try:
            connection.row_factory = sqlite3.Row
            row = connection.execute(
                "SELECT * FROM coding_missions WHERE mission_id=?",
                (str(mission_id),),
            ).fetchone()
        finally:
            connection.close()
        if not row:
            raise KeyError("coding_mission_not_found")
        return self._mission_from_row(row)

    def list_missions(self, limit=30):
        connection = sqlite3.connect(
            str(self.path),
            timeout=8,
            isolation_level=None,
        )
        try:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                "SELECT * FROM coding_missions "
                "ORDER BY updated_at DESC LIMIT ?",
                (max(1, min(int(limit or 30), 200)),),
            ).fetchall()
        finally:
            connection.close()
        return [self._mission_from_row(row) for row in rows]

    def update_mission_payload(self, mission_id, patch):
        now = _now()
        patch = dict(patch or {})
        with self._lock:
            connection = sqlite3.connect(
                str(self.path),
                timeout=8,
                isolation_level=None,
            )
            try:
                connection.row_factory = sqlite3.Row
                connection.execute("BEGIN IMMEDIATE")
                row = connection.execute(
                    "SELECT * FROM coding_missions WHERE mission_id=?",
                    (str(mission_id),),
                ).fetchone()
                if not row:
                    raise KeyError("coding_mission_not_found")
                current = self._mission_from_row(row)
                updated = {
                    **current,
                    **patch,
                    "mission_id": current["mission_id"],
                    "state": current["state"],
                    "version": int(current["version"]) + 1,
                    "updated_at": now,
                }
                connection.execute(
                    "UPDATE coding_missions SET payload_json=?,version=?,"
                    "updated_at=? WHERE mission_id=? AND version=?",
                    (
                        canonical_json(updated),
                        updated["version"],
                        now,
                        current["mission_id"],
                        current["version"],
                    ),
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
            finally:
                connection.close()
        return self.get_mission(mission_id)

    def get_mission_by_incident(self, incident_id):
        for mission in self.list_missions(limit=200):
            if str(mission.get("incident_id") or "") == str(incident_id):
                return mission
        raise KeyError("coding_mission_not_found")

    def transition_mission(
        self,
        mission_id,
        target,
        *,
        actor="system",
        reason="",
        payload=None,
    ):
        mission_id = str(mission_id or "")
        target = str(target or "")
        now = _now()
        with self._lock:
            connection = sqlite3.connect(
                str(self.path),
                timeout=8,
                isolation_level=None,
            )
            try:
                connection.row_factory = sqlite3.Row
                connection.execute("BEGIN IMMEDIATE")
                row = connection.execute(
                    "SELECT * FROM coding_missions WHERE mission_id=?",
                    (mission_id,),
                ).fetchone()
                if not row:
                    raise KeyError("coding_mission_not_found")
                current = self._mission_from_row(row)
                try:
                    transition_mission(current["state"], target)
                except MissionTransitionError:
                    raise
                updated = {
                    **current,
                    "state": target,
                    "version": int(current["version"]) + 1,
                    "updated_at": now,
                }
                connection.execute(
                    "UPDATE coding_missions SET state=?,payload_json=?,"
                    "version=?,updated_at=? WHERE mission_id=? AND version=?",
                    (
                        target,
                        canonical_json(updated),
                        updated["version"],
                        now,
                        mission_id,
                        current["version"],
                    ),
                )
                self._append_mission_event(
                    connection,
                    mission_id,
                    current["state"],
                    target,
                    actor,
                    reason,
                    payload,
                    now,
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
            finally:
                connection.close()
        return self.get_mission(mission_id)

    def mission_events(self, mission_id):
        connection = sqlite3.connect(
            str(self.path),
            timeout=8,
            isolation_level=None,
        )
        try:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                "SELECT payload_json FROM coding_mission_events "
                "WHERE mission_id=? ORDER BY sequence",
                (str(mission_id),),
            ).fetchall()
        finally:
            connection.close()
        return [_json_load(row["payload_json"], {}) for row in rows]

    def verify_mission_events(self, mission_id):
        rows = self.mission_events(mission_id)
        previous_hash = ""
        for expected, event in enumerate(rows, start=1):
            if int(event.get("sequence") or 0) != expected:
                return False
            if str(event.get("previous_hash") or "") != previous_hash:
                return False
            payload = {
                key: value
                for key, value in event.items()
                if key != "event_hash"
            }
            if stable_hash(payload) != event.get("event_hash"):
                return False
            previous_hash = str(event.get("event_hash") or "")
        return True

    def save_artifact(
        self,
        *,
        mission_id,
        artifact_type,
        sha256,
        path,
        payload=None,
    ):
        artifact_id = "artifact_" + stable_hash({
            "mission_id": str(mission_id),
            "artifact_type": str(artifact_type),
            "sha256": str(sha256),
        })[:24]
        now = _now()
        record = {
            "artifact_id": artifact_id,
            "mission_id": str(mission_id),
            "artifact_type": str(artifact_type),
            "sha256": str(sha256),
            "path": str(path),
            "payload": dict(payload or {}),
            "created_at": now,
        }
        connection = sqlite3.connect(
            str(self.path),
            timeout=8,
            isolation_level=None,
        )
        try:
            connection.execute(
                "INSERT OR IGNORE INTO coding_artifacts("
                "artifact_id,mission_id,artifact_type,sha256,path,"
                "payload_json,created_at) VALUES(?,?,?,?,?,?,?)",
                (
                    artifact_id,
                    str(mission_id),
                    str(artifact_type),
                    str(sha256),
                    str(path),
                    canonical_json(record["payload"]),
                    now,
                ),
            )
        finally:
            connection.close()
        return record

    def list_artifacts(self, mission_id):
        connection = sqlite3.connect(
            str(self.path),
            timeout=8,
            isolation_level=None,
        )
        try:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                "SELECT * FROM coding_artifacts WHERE mission_id=? "
                "ORDER BY created_at,rowid",
                (str(mission_id),),
            ).fetchall()
        finally:
            connection.close()
        return [
            {
                "artifact_id": row["artifact_id"],
                "mission_id": row["mission_id"],
                "artifact_type": row["artifact_type"],
                "sha256": row["sha256"],
                "path": row["path"],
                "payload": _json_load(row["payload_json"], {}),
                "created_at": row["created_at"],
            }
            for row in rows
        ]

    def release_health(self):
        doctor = self.doctor()
        with self._lock:
            connection = sqlite3.connect(
                str(self.path),
                timeout=8,
                isolation_level=None,
            )
            try:
                missions = int(connection.execute(
                    "SELECT COUNT(*) FROM coding_missions"
                ).fetchone()[0])
                artifacts = int(connection.execute(
                    "SELECT COUNT(*) FROM coding_artifacts"
                ).fetchone()[0])
                broken = sum(
                    not self.verify_mission_events(item["mission_id"])
                    for item in self.list_missions(limit=200)
                )
            finally:
                connection.close()
        return {
            **doctor,
            "missions": missions,
            "artifacts": artifacts,
            "broken_event_chains": broken,
        }


__all__ = [
    "CodingReleaseStore",
    "MISSION_STATES",
    "RELEASE_SCHEMA",
]
