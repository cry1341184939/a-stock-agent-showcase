from __future__ import annotations

import json
import re
import sqlite3
import subprocess
import urllib.request
from pathlib import Path

from .services import _list_windows_processes


SENSITIVE_PATTERN = re.compile(
    r"(?i)(api[_-]?key|token|secret|password|authorization)"
    r"(\s*[:=]\s*)([^\s,;]+)"
)
LONG_TOKEN_PATTERN = re.compile(r"\b[a-f0-9]{48,}\b", re.IGNORECASE)
ALLOWED_SQL = re.compile(
    r"^\s*(select|with|pragma)\b",
    re.IGNORECASE,
)


def _redact(value):
    if isinstance(value, dict):
        return {
            str(key): _redact(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact(item) for item in value]
    if not isinstance(value, str):
        return value
    text = SENSITIVE_PATTERN.sub(
        lambda match: match.group(1) + match.group(2) + "[已脱敏]",
        value,
    )
    return LONG_TOKEN_PATTERN.sub("[已脱敏]", text)


def _inside(root: Path, value) -> Path:
    path = Path(str(value or ""))
    if not path.is_absolute():
        path = root / path
    path = path.resolve()
    if path != root and root not in path.parents:
        raise ValueError("path_outside_allowed_root")
    return path


class ProductionRepairReadTools:
    def __init__(
        self,
        project_root,
        data_dir,
        *,
        process_lister=None,
        api_reader=None,
        scheduler_reader=None,
    ):
        self.project_root = Path(project_root).resolve()
        self.data_dir = Path(data_dir).resolve()
        self.process_lister = process_lister or _list_windows_processes
        self.api_reader = api_reader or self._http_json
        self.scheduler_reader = scheduler_reader or self._scheduled_tasks
        self.databases = {
            "data_store": self.project_root / "data_store.db",
            "governance": self.project_root / "governance.db",
            "research": (
                self.project_root / "research" / "knowledge.db"
            ),
            "message_agent": self.project_root / "message_agent.db",
            "wechat_channel": self.data_dir / "wechat_channel.db",
            "repair_agent": self.data_dir / "repair_agent.db",
        }
        self.api_targets = {
            "agent_health": "http://127.0.0.1:8765/api/health",
            "repair_health": (
                "http://127.0.0.1:8766/api/repair/health"
            ),
            "wechat_status": (
                "http://127.0.0.1:8765/api/wechat/agent/status"
            ),
        }

    def providers(self):
        return {
            "process": self.read_processes,
            "port": self.read_ports,
            "api": self.read_api,
            "log": self.read_log,
            "db": self.read_database,
            "config": self.read_config,
            "scheduler": self.read_scheduler,
            "wechat": self.read_wechat,
        }

    def read_processes(self, arguments):
        root = str(self.project_root).replace("/", "\\").casefold()
        rows = []
        for record in self.process_lister() or ():
            command = str(
                getattr(record, "command_line", "") or ""
            )
            normalized = command.replace("/", "\\").casefold()
            if root not in normalized:
                continue
            rows.append({
                "name": str(getattr(record, "name", "") or ""),
                "pid": int(getattr(record, "pid", 0) or 0),
                "command_line": _redact(command)[-1000:],
            })
            if len(rows) >= 100:
                break
        return {"processes": rows, "count": len(rows)}

    def _run_json_powershell(self, script):
        completed = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                script,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            check=False,
        )
        raw = (completed.stdout or "").strip()
        if completed.returncode != 0:
            raise RuntimeError("powershell_read_failed")
        if not raw:
            return []
        payload = json.loads(raw)
        return payload if isinstance(payload, list) else [payload]

    def read_ports(self, arguments):
        script = (
            "$ports=@(8765,8766,8899);"
            "Get-NetTCPConnection -State Listen | "
            "Where-Object { $ports -contains $_.LocalPort } | "
            "Select-Object LocalAddress,LocalPort,OwningProcess | "
            "ConvertTo-Json -Compress"
        )
        return {
            "listeners": _redact(
                self._run_json_powershell(script)
            )
        }

    @staticmethod
    def _http_json(url):
        with urllib.request.urlopen(url, timeout=4) as response:
            return json.loads(
                response.read().decode("utf-8", errors="replace")
            )

    def read_api(self, arguments):
        name = str((arguments or {}).get("name") or "")
        url = str((arguments or {}).get("url") or "")
        target = self.api_targets.get(name)
        if target is None:
            target = url if url in self.api_targets.values() else ""
        if not target:
            raise ValueError("api_target_not_registered")
        try:
            payload = self.api_reader(target)
            return {
                "url": target,
                "ok": True,
                "payload": _redact(payload),
            }
        except Exception as exc:
            return {
                "url": target,
                "ok": False,
                "error": type(exc).__name__,
                "detail": str(exc)[:240],
            }

    def read_log(self, arguments):
        value = str((arguments or {}).get("path") or "")
        try:
            path = _inside(self.project_root, value)
        except ValueError as exc:
            raise ValueError("log_path_not_allowed") from exc
        allowed_logs = (self.project_root / "logs").resolve()
        watchdog_log = (self.project_root / "watchdog.log").resolve()
        if path != watchdog_log and allowed_logs not in path.parents:
            raise ValueError("log_path_not_allowed")
        if not path.is_file():
            raise FileNotFoundError(str(path))
        lines = max(
            1,
            min(int((arguments or {}).get("lines") or 100), 500),
        )
        content = path.read_text(
            encoding="utf-8",
            errors="replace",
        ).splitlines()
        return {
            "path": value,
            "lines": len(content[-lines:]),
            "text": _redact("\n".join(content[-lines:]))[-20000:],
        }

    def read_database(self, arguments):
        name = str((arguments or {}).get("database") or "")
        path = self.databases.get(name)
        if path is None:
            raise ValueError("database_not_registered")
        path = path.resolve()
        if not path.is_file():
            raise FileNotFoundError(str(path))
        query = str((arguments or {}).get("query") or "").strip()
        query = query.rstrip(";").strip()
        if (
            not query
            or ";" in query
            or not ALLOWED_SQL.match(query)
        ):
            raise ValueError("sql_read_only_required")
        parameters = (arguments or {}).get("parameters") or []
        if not isinstance(parameters, list):
            raise ValueError("sql_parameters_invalid")
        uri = path.as_uri() + "?mode=ro"
        connection = sqlite3.connect(uri, uri=True, timeout=4)
        try:
            cursor = connection.execute(query, tuple(parameters))
            columns = [
                str(item[0])
                for item in (cursor.description or ())
            ]
            rows = cursor.fetchmany(200)
        finally:
            connection.close()
        return {
            "database": name,
            "columns": columns,
            "rows": [_redact(list(row)) for row in rows],
            "row_count": len(rows),
        }

    def read_config(self, arguments):
        value = str(
            (arguments or {}).get("path") or "config.yaml"
        )
        path = _inside(self.project_root, value)
        if path != (self.project_root / "config.yaml").resolve():
            raise ValueError("config_path_not_allowed")
        if not path.is_file():
            raise FileNotFoundError(str(path))
        try:
            import yaml
        except Exception as exc:
            raise ValueError("yaml_parser_unavailable") from exc
        payload = yaml.safe_load(
            path.read_text(encoding="utf-8")
        )
        return {
            "path": "config.yaml",
            "config": _redact(payload),
        }

    def _scheduled_tasks(self):
        script = (
            "$names=@('CodexAStock_AM','CodexAStock_Noon',"
            "'CodexAStock_KeepAlive','CodexAStock_WeixinMessageWorker');"
            "Get-ScheduledTask -TaskName $names -ErrorAction SilentlyContinue | "
            "Select-Object TaskName,State | ConvertTo-Json -Compress"
        )
        return self._run_json_powershell(script)

    def read_scheduler(self, arguments):
        return {"tasks": _redact(self.scheduler_reader())}

    def read_wechat(self, arguments):
        return self.read_api({"name": "wechat_status"})


__all__ = ["ProductionRepairReadTools"]
