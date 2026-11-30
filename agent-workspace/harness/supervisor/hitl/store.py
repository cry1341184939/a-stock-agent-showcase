from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

from harness.contracts import canonical_json, stable_hash

from .contracts import (
    HITLTransitionError,
    HumanTask,
    PendingSideEffect,
    validate_transition,
)


SCHEMA = """
CREATE TABLE IF NOT EXISTS human_tasks (
    task_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    node_id TEXT NOT NULL,
    approval_id TEXT NOT NULL,
    state TEXT NOT NULL,
    plan_hash TEXT NOT NULL,
    checkpoint_id TEXT NOT NULL,
    side_effect_json TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    lease_id TEXT NOT NULL,
    lease_expires_at TEXT NOT NULL,
    actor TEXT NOT NULL,
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    version INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS human_task_events (
    task_id TEXT NOT NULL,
    sequence INTEGER NOT NULL,
    event_id TEXT NOT NULL,
    from_state TEXT NOT NULL,
    to_state TEXT NOT NULL,
    event_hash TEXT NOT NULL,
    previous_hash TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY(task_id, sequence),
    UNIQUE(event_id)
);
CREATE INDEX IF NOT EXISTS idx_human_tasks_state
    ON human_tasks(state, expires_at);
"""


def _now():
    return datetime.now().astimezone()


def _parse(value):
    parsed = datetime.fromisoformat(str(value))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=_now().tzinfo)
    return parsed


def _row_to_task(row):
    return HumanTask(
        task_id=row["task_id"],
        run_id=row["run_id"],
        node_id=row["node_id"],
        approval_id=row["approval_id"],
        state=row["state"],
        plan_hash=row["plan_hash"],
        checkpoint_id=row["checkpoint_id"],
        side_effect=PendingSideEffect.from_dict(
            json.loads(row["side_effect_json"])
        ),
        expires_at=row["expires_at"],
        lease_id=row["lease_id"],
        lease_expires_at=row["lease_expires_at"],
        actor=row["actor"],
        reason=row["reason"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        version=int(row["version"]),
    )


class HITLStore:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    @contextmanager
    def connection(self):
        connection = sqlite3.connect(
            str(self.path),
            timeout=10,
            isolation_level=None,
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA busy_timeout=5000")
        try:
            yield connection
        finally:
            connection.close()

    def _initialize(self):
        with self.connection() as connection:
            connection.executescript(SCHEMA)
            connection.executescript("""
            CREATE TRIGGER IF NOT EXISTS human_task_events_no_update
            BEFORE UPDATE ON human_task_events BEGIN
                SELECT RAISE(ABORT, 'human_task_events_append_only');
            END;
            CREATE TRIGGER IF NOT EXISTS human_task_events_no_delete
            BEFORE DELETE ON human_task_events BEGIN
                SELECT RAISE(ABORT, 'human_task_events_append_only');
            END;
            """)

    def _append_event(
        self,
        connection,
        task_id,
        from_state,
        to_state,
        actor,
        reason,
        payload=None,
        when=None,
    ):
        row = connection.execute(
            "SELECT sequence,event_hash FROM human_task_events "
            "WHERE task_id=? ORDER BY sequence DESC LIMIT 1",
            (task_id,),
        ).fetchone()
        sequence = int(row["sequence"] if row else 0) + 1
        previous_hash = str(row["event_hash"] if row else "")
        event = {
            "event_id": "hitl_evt_" + uuid.uuid4().hex,
            "task_id": task_id,
            "sequence": sequence,
            "from_state": str(from_state or ""),
            "to_state": str(to_state or ""),
            "actor": str(actor or "system"),
            "reason": str(reason or ""),
            "payload": dict(payload or {}),
            "previous_hash": previous_hash,
            "created_at": (when or _now()).isoformat(timespec="milliseconds"),
        }
        event["event_hash"] = stable_hash(event)
        connection.execute(
            "INSERT INTO human_task_events(task_id,sequence,event_id,"
            "from_state,to_state,event_hash,previous_hash,payload_json,"
            "created_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (
                task_id,
                sequence,
                event["event_id"],
                event["from_state"],
                event["to_state"],
                event["event_hash"],
                previous_hash,
                canonical_json(event),
                event["created_at"],
            ),
        )
        return event

    def create(self, task, initial_states=()):
        now = _now()
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                existing = connection.execute(
                    "SELECT * FROM human_tasks WHERE task_id=?",
                    (task.task_id,),
                ).fetchone()
                if existing:
                    connection.commit()
                    return _row_to_task(existing)
                values = task.to_dict()
                values.pop("schema_version", None)
                values["side_effect_json"] = canonical_json(
                    values.pop("side_effect")
                )
                connection.execute(
                    "INSERT INTO human_tasks(task_id,run_id,node_id,"
                    "approval_id,state,plan_hash,checkpoint_id,side_effect_json,"
                    "expires_at,lease_id,lease_expires_at,actor,reason,"
                    "created_at,updated_at,version) VALUES("
                    ":task_id,:run_id,:node_id,:approval_id,:state,:plan_hash,"
                    ":checkpoint_id,:side_effect_json,:expires_at,:lease_id,"
                    ":lease_expires_at,:actor,:reason,:created_at,:updated_at,:version)",
                    values,
                )
                previous = ""
                for from_state, to_state in initial_states:
                    self._append_event(
                        connection,
                        task.task_id,
                        from_state,
                        to_state,
                        task.actor or "system",
                        task.reason,
                        when=now,
                    )
                    previous = to_state
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return self.get(task.task_id)

    def get(self, task_id):
        with self.connection() as connection:
            row = connection.execute(
                "SELECT * FROM human_tasks WHERE task_id=?",
                (str(task_id),),
            ).fetchone()
        if row is None:
            raise KeyError("human_task_not_found")
        return _row_to_task(row)

    def list_tasks(self):
        with self.connection() as connection:
            rows = connection.execute(
                "SELECT * FROM human_tasks ORDER BY updated_at DESC"
            ).fetchall()
        return [_row_to_task(row) for row in rows]

    def events(self, task_id):
        with self.connection() as connection:
            rows = connection.execute(
                "SELECT payload_json FROM human_task_events "
                "WHERE task_id=? ORDER BY sequence",
                (str(task_id),),
            ).fetchall()
        return [json.loads(row["payload_json"]) for row in rows]

    def verify_events(self, task_id):
        rows = self.events(task_id)
        previous_hash = ""
        for expected, event in enumerate(rows, start=1):
            if int(event.get("sequence") or 0) != expected:
                return False
            if str(event.get("previous_hash") or "") != previous_hash:
                return False
            expected_hash = event.get("event_hash")
            payload = {
                key: value for key, value in event.items()
                if key != "event_hash"
            }
            if stable_hash(payload) != expected_hash:
                return False
            previous_hash = str(expected_hash or "")
        return True

    def transition(
        self,
        task_id,
        target,
        actor,
        reason,
        payload=None,
        expected_lease_id="",
        require_lease=False,
        when=None,
    ):
        when = when or _now()
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                row = connection.execute(
                    "SELECT * FROM human_tasks WHERE task_id=?",
                    (str(task_id),),
                ).fetchone()
                if row is None:
                    raise KeyError("human_task_not_found")
                current = _row_to_task(row)
                if (
                    current.lease_id
                    and current.lease_expires_at
                    and _parse(current.lease_expires_at) > when
                    and current.lease_id != expected_lease_id
                ):
                    raise HITLTransitionError("lease_active")
                if require_lease and current.lease_id != expected_lease_id:
                    raise HITLTransitionError("lease_required")
                validate_transition(current.state, target)
                lease_id = current.lease_id
                lease_expires_at = current.lease_expires_at
                if target in {
                    "completed", "rolled_back", "reconcile_required",
                    "failed", "cancelled", "rejected", "expired",
                }:
                    lease_id = ""
                    lease_expires_at = ""
                connection.execute(
                    "UPDATE human_tasks SET state=?,actor=?,reason=?,"
                    "lease_id=?,lease_expires_at=?,updated_at=?,version=? "
                    "WHERE task_id=? AND version=?",
                    (
                        target,
                        str(actor or "system"),
                        str(reason or ""),
                        lease_id,
                        lease_expires_at,
                        when.isoformat(timespec="milliseconds"),
                        current.version + 1,
                        current.task_id,
                        current.version,
                    ),
                )
                self._append_event(
                    connection,
                    current.task_id,
                    current.state,
                    target,
                    actor,
                    reason,
                    payload=payload,
                    when=when,
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return self.get(task_id)

    def claim_lease(self, task_id, owner_id, lease_seconds=60):
        now = _now()
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                row = connection.execute(
                    "SELECT * FROM human_tasks WHERE task_id=?",
                    (str(task_id),),
                ).fetchone()
                if row is None:
                    raise KeyError("human_task_not_found")
                current = _row_to_task(row)
                if current.state not in {"approved", "resuming"}:
                    raise HITLTransitionError("task_not_resumable")
                if (
                    current.lease_id
                    and current.lease_expires_at
                    and _parse(current.lease_expires_at) > now
                    and current.lease_id != str(owner_id)
                ):
                    raise HITLTransitionError("lease_active")
                if current.state == "approved":
                    validate_transition(current.state, "resuming")
                    from_state = "approved"
                else:
                    from_state = "resuming"
                lease_expires_at = (
                    now + timedelta(seconds=max(1, int(lease_seconds)))
                ).isoformat(timespec="seconds")
                connection.execute(
                    "UPDATE human_tasks SET state='resuming',lease_id=?,"
                    "lease_expires_at=?,updated_at=?,version=? "
                    "WHERE task_id=? AND version=?",
                    (
                        str(owner_id),
                        lease_expires_at,
                        now.isoformat(timespec="milliseconds"),
                        current.version + 1,
                        task_id,
                        current.version,
                    ),
                )
                self._append_event(
                    connection,
                    task_id,
                    from_state,
                    "resuming",
                    owner_id,
                    "lease_claimed",
                    payload={"lease_expires_at": lease_expires_at},
                    when=now,
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return self.get(task_id)

    def expire_due(self, when=None):
        when = when or _now()
        tasks = [
            task for task in self.list_tasks()
            if task.state in {"checkpointed", "awaiting_user", "approved"}
            and task.expires_at
            and _parse(task.expires_at) <= when
        ]
        for task in tasks:
            self.transition(
                task.task_id,
                "expired",
                actor="system",
                reason="approval_expired",
                when=when,
            )
        return len(tasks)

    def metrics(self):
        tasks = self.list_tasks()
        events = []
        for task in tasks:
            events.extend(self.events(task.task_id))
        approved = sum(
            item["to_state"] == "approved" for item in events
        )
        rejected = sum(
            item["to_state"] == "rejected" for item in events
        )
        expired = sum(
            item["to_state"] == "expired" for item in events
        )
        resumed = {
            item["task_id"]
            for item in events
            if item["to_state"] == "resuming"
        }
        completed = {
            item["task_id"]
            for item in events
            if item["to_state"] == "completed"
        }
        compensating = {
            item["task_id"]
            for item in events
            if item["to_state"] == "compensating"
        }
        rolled_back = {
            item["task_id"]
            for item in events
            if item["to_state"] == "rolled_back"
        }
        total = len(tasks)
        decisions = approved + rejected + expired
        invalid = rejected + expired
        unresolved = sum(
            task.state == "reconcile_required" for task in tasks
        )
        broken_chains = sum(
            not self.verify_events(task.task_id) for task in tasks
        )
        return {
            "tasks": total,
            "approval_pass_rate": (
                round(approved / decisions * 100, 1)
                if decisions else None
            ),
            "invalid_approval_ratio": (
                round(invalid / total * 100, 1) if total else None
            ),
            "task_loss_rate": (
                round(broken_chains / total * 100, 1)
                if total else None
            ),
            "recovery_success_rate": (
                round(len(completed & resumed) / len(resumed) * 100, 1)
                if resumed else None
            ),
            "rollback_success_rate": (
                round(len(rolled_back & compensating) / len(compensating) * 100, 1)
                if compensating else None
            ),
            "unresolved_reconcile_ratio": (
                round(unresolved / total * 100, 1)
                if total else None
            ),
            "unresolved": unresolved,
            "broken_event_chains": broken_chains,
        }

    def health(self):
        with self.connection() as connection:
            return {
                "ok": connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok",
                "quick_check": connection.execute("PRAGMA quick_check").fetchone()[0],
                "tasks": connection.execute(
                    "SELECT count(*) FROM human_tasks"
                ).fetchone()[0],
                "events": connection.execute(
                    "SELECT count(*) FROM human_task_events"
                ).fetchone()[0],
                "event_chains": {
                    task.task_id: self.verify_events(task.task_id)
                    for task in self.list_tasks()
                },
                "path": str(self.path),
            }


__all__ = ["HITLStore"]
