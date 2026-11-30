from __future__ import annotations

import json
import os
import re
import sqlite3
import urllib.request
from datetime import datetime
from pathlib import Path


CODE_RE = re.compile(r"^\d{6}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class ReadOnlySources:
    def __init__(
        self,
        project_root,
        *,
        workspace_reader=None,
        workspace_api_url="http://127.0.0.1:8765/api/workspace",
    ):
        self.project_root = Path(project_root).resolve()
        self.workspace_reader = workspace_reader
        self.workspace_api_url = str(workspace_api_url)
        appdata = Path(
            os.environ.get(
                "APPDATA",
                str(Path.home() / "AppData" / "Roaming"),
            )
        )
        workspace_data = appdata / "agent-workspace" / "workspace-data"
        self.databases = {
            "data_store": self.project_root / "data_store.db",
            "governance": self.project_root / "governance.db",
            "research": self.project_root / "research" / "knowledge.db",
            "message_agent": self.project_root / "message_agent.db",
            "wechat_channel": workspace_data / "wechat_channel.db",
            "repair_agent": workspace_data / "repair_agent.db",
            "agent_upgrade_plan": (
                self.project_root
                / "cache"
                / "agent_upgrade_plan.db"
            ),
        }

    def _now(self):
        return datetime.now().astimezone().isoformat(
            timespec="seconds"
        )

    def _readonly_connection(self, path):
        path = Path(path).resolve()
        if not path.exists():
            raise ValueError("database_unavailable:" + path.name)
        return sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)

    def database_health(self):
        result = {}
        for name, path in self.databases.items():
            if not path.exists():
                result[name] = {
                    "exists": False,
                    "integrity": "missing",
                    "quick_check": "missing",
                }
                continue
            connection = self._readonly_connection(path)
            try:
                result[name] = {
                    "exists": True,
                    "bytes": path.stat().st_size,
                    "integrity": connection.execute(
                        "PRAGMA integrity_check"
                    ).fetchone()[0],
                    "quick_check": connection.execute(
                        "PRAGMA quick_check"
                    ).fetchone()[0],
                }
            finally:
                connection.close()
        return result

    def workspace_snapshot(self):
        if self.workspace_reader is not None:
            return dict(self.workspace_reader() or {})
        request = urllib.request.Request(
            self.workspace_api_url,
            method="GET",
            headers={"Accept": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=10) as response:
            payload = json.loads(response.read().decode("utf-8"))
        return dict(payload or {})

    def research_summary(self):
        path = self.databases["research"]
        if not path.exists():
            raise ValueError("database_unavailable:knowledge.db")
        connection = self._readonly_connection(path)
        try:
            counts = {}
            for table in (
                "videos",
                "transcript_segments",
                "predictions",
                "outcomes",
                "research_events",
                "pending_actions",
            ):
                counts[table] = connection.execute(
                    f"SELECT COUNT(*) FROM {table}"
                ).fetchone()[0]
            latest = connection.execute(
                "SELECT MAX(substr(COALESCE("
                "published_at, processed_at, created_at),1,10)) "
                "FROM videos"
            ).fetchone()[0]
        finally:
            connection.close()
        return {
            "counts": counts,
            "latest_video_date": latest,
            "observed_at": self._now(),
        }

    def minute_window(self, code, date, limit=50):
        code = str(code or "").strip()
        date = str(date or "").strip() or datetime.now().date().isoformat()
        if not CODE_RE.fullmatch(code):
            raise ValueError("invalid_stock_code")
        if not DATE_RE.fullmatch(date):
            raise ValueError("invalid_trade_date")
        limit = max(1, min(int(limit or 50), 200))
        connection = self._readonly_connection(
            self.databases["data_store"]
        )
        connection.row_factory = sqlite3.Row
        try:
            rows = [
                dict(row)
                for row in connection.execute(
                    "SELECT date, code, time, price, volume, amount "
                    "FROM minute_data WHERE date=? AND code=? "
                    "ORDER BY time DESC LIMIT ?",
                    (date, code, limit),
                )
            ]
        finally:
            connection.close()
        return {
            "date": date,
            "code": code,
            "rows": rows,
            "row_count": len(rows),
            "observed_at": self._now(),
        }

    def dispatch(self, action, params=None):
        params = dict(params or {})
        handlers = {
            "database_health": lambda: self.database_health(),
            "workspace_snapshot": lambda: self.workspace_snapshot(),
            "research_summary": lambda: self.research_summary(),
            "minute_window": lambda: self.minute_window(
                params.get("code"),
                params.get("date"),
                params.get("limit"),
            ),
        }
        handler = handlers.get(str(action or ""))
        if handler is None:
            raise ValueError("unknown_action")
        return {
            "ok": True,
            "action": str(action),
            "data": handler(),
            "observed_at": self._now(),
        }


__all__ = ["ReadOnlySources"]
