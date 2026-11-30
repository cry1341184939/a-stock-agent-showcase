from __future__ import annotations

import json
import os
import threading
from pathlib import Path

from harness.contracts import canonical_json
from harness.trace_store import TraceStore

from . import models


class SupervisorStore:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    def _run_path(self, run_id):
        return self.root / "runs" / (str(run_id) + ".json")

    def save_run(self, run):
        with self._lock:
            path = self._run_path(run.run_id)
            path.parent.mkdir(parents=True, exist_ok=True)
            temp = path.with_suffix(".json.tmp")
            temp.write_text(canonical_json(run.to_dict()), encoding="utf-8")
            os.replace(temp, path)
        return run

    def load_run(self, run_id):
        with self._lock:
            try:
                payload = json.loads(
                    self._run_path(run_id).read_text(encoding="utf-8")
                )
            except Exception as exc:
                raise ValueError("run_not_found") from exc
            nodes = [
                models.TaskNode(**node)
                for node in payload.get("nodes", [])
            ]
            payload["nodes"] = nodes
            payload.pop("schema_version", None)
            return models.SupervisorRun(**payload)

    def append_event(self, run_id, value):
        with self._lock:
            store = TraceStore(
                self.root / "events" / (str(run_id) + ".jsonl")
            )
            return store.append({
                "run_id": run_id,
                **dict(value or {}),
            }).to_dict()

    def events(self, run_id, after_seq=0):
        with self._lock:
            store = TraceStore(
                self.root / "events" / (str(run_id) + ".jsonl")
            )
            return store.read(after_seq=after_seq)

    def list_runs(self, limit=20):
        limit = max(1, min(int(limit or 20), 100))
        rows = []
        with self._lock:
            paths = sorted(
                (self.root / "runs").glob("*.json"),
                key=lambda path: path.stat().st_mtime,
                reverse=True,
            )
            for path in paths:
                try:
                    payload = json.loads(path.read_text(encoding="utf-8"))
                except Exception:
                    continue
                nodes = [
                    item for item in payload.get("nodes", [])
                    if isinstance(item, dict)
                ]
                event_path = (
                    self.root / "events" / (
                        str(payload.get("run_id") or path.stem)
                        + ".jsonl"
                    )
                )
                last_event = None
                if event_path.exists():
                    try:
                        lines = event_path.read_text(
                            encoding="utf-8"
                        ).splitlines()
                        if lines:
                            last_event = json.loads(lines[-1])
                    except Exception:
                        last_event = None
                rows.append({
                    "run_id": str(payload.get("run_id") or path.stem),
                    "scenario_id": str(payload.get("scenario_id") or ""),
                    "goal": str(payload.get("goal") or ""),
                    "status": str(payload.get("status") or "unknown"),
                    "execution_status": str(
                        payload.get("execution_status") or "unknown"
                    ),
                    "created_at": str(payload.get("created_at") or ""),
                    "updated_at": str(payload.get("updated_at") or ""),
                    "terminal_reason": str(
                        payload.get("terminal_reason") or ""
                    ),
                    "recovered_from_checkpoint": bool(
                        payload.get("recovered_from_checkpoint")
                    ),
                    "node_count": len(nodes),
                    "node_statuses": sorted({
                        str(item.get("execution_status") or "unknown")
                        for item in nodes
                    }),
                    "agent_ids": sorted({
                        str(item.get("agent_id") or "")
                        for item in nodes
                        if item.get("agent_id")
                    }),
                    "task_types": sorted({
                        str(item.get("task_type") or "")
                        for item in nodes
                        if item.get("task_type")
                    }),
                    "artifact_types": sorted({
                        str(
                            (item.get("result") or {}).get(
                                "artifact_type"
                            )
                            or ""
                        )
                        for item in nodes
                        if isinstance(item.get("result"), dict)
                        and (item.get("result") or {}).get(
                            "artifact_type"
                        )
                    }),
                    "agent_artifacts": {
                        agent_id: sorted({
                            str(
                                (item.get("result") or {}).get(
                                    "artifact_type"
                                )
                                or ""
                            )
                            for item in nodes
                            if str(
                                item.get("agent_id") or ""
                            ) == agent_id
                            and isinstance(
                                item.get("result"), dict
                            )
                            and (item.get("result") or {}).get(
                                "artifact_type"
                            )
                        })
                        for agent_id in sorted({
                            str(item.get("agent_id") or "")
                            for item in nodes
                            if item.get("agent_id")
                        })
                    },
                    "last_event": (
                        {
                            "kind": str(last_event.get("kind") or ""),
                            "summary": str(
                                last_event.get("summary") or ""
                            ),
                            "occurred_at": str(
                                last_event.get("occurred_at") or ""
                            ),
                        }
                        if last_event else None
                    ),
                })
        rows.sort(
            key=lambda item: (
                item["updated_at"],
                item["run_id"],
            ),
            reverse=True,
        )
        return rows[:limit]

    def load_all_runs(self):
        runs = []
        with self._lock:
            paths = sorted((self.root / "runs").glob("*.json"))
            for path in paths:
                try:
                    payload = json.loads(
                        path.read_text(encoding="utf-8")
                    )
                    nodes = [
                        models.TaskNode(**node)
                        for node in payload.get("nodes", [])
                    ]
                    payload["nodes"] = nodes
                    payload.pop("schema_version", None)
                    runs.append(models.SupervisorRun(**payload))
                except Exception:
                    continue
        return runs

    def list_context_metrics(self, limit=100):
        limit = max(1, min(int(limit or 100), 100))
        rows = []
        with self._lock:
            paths = sorted(
                (self.root / "runs").glob("*.json"),
                key=lambda path: path.stat().st_mtime,
                reverse=True,
            )[:limit]
            for path in paths:
                try:
                    payload = json.loads(
                        path.read_text(encoding="utf-8")
                    )
                except Exception:
                    continue
                run_id = str(
                    payload.get("run_id") or path.stem
                )
                for node in payload.get("nodes", []):
                    if not isinstance(node, dict):
                        continue
                    result = node.get("result")
                    if not isinstance(result, dict):
                        continue
                    content = result.get("artifact_content")
                    if not isinstance(content, dict):
                        continue
                    metrics = content.get("context_metrics")
                    if not isinstance(metrics, dict):
                        continue
                    rows.append({
                        **metrics,
                        "run_id": run_id,
                        "node_id": str(node.get("node_id") or ""),
                    })
        return rows

    def recent_events(self, limit=50):
        limit = max(1, min(int(limit or 50), 200))
        rows = []
        with self._lock:
            paths = list((self.root / "events").glob("*.jsonl"))
            for path in paths:
                try:
                    lines = path.read_text(
                        encoding="utf-8"
                    ).splitlines()
                except Exception:
                    continue
                for line in lines:
                    if not line.strip():
                        continue
                    try:
                        event = json.loads(line)
                    except Exception:
                        continue
                    rows.append({
                        **event,
                        "run_id": str(
                            event.get("run_id") or path.stem
                        ),
                    })
        rows.sort(
            key=lambda item: (
                str(item.get("occurred_at") or ""),
                int(item.get("sequence") or 0),
            ),
            reverse=True,
        )
        return rows[:limit]

    def save_idempotency(self, values):
        with self._lock:
            path = self.root / "idempotency.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            temp = path.with_suffix(".json.tmp")
            temp.write_text(canonical_json(values), encoding="utf-8")
            os.replace(temp, path)

    def idempotency(self):
        with self._lock:
            try:
                payload = json.loads(
                    (self.root / "idempotency.json").read_text(
                        encoding="utf-8"
                    )
                )
                return {
                    str(key): str(value)
                    for key, value in payload.items()
                }
            except Exception:
                return {}


__all__ = ["SupervisorStore"]
