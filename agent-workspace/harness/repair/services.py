from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace


REGISTERED_SERVICE_IDS = frozenset({"agent_backend"})


@dataclass(frozen=True)
class ServiceRegistration:
    service_id: str
    script: Path
    arguments: tuple[str, ...]
    health_url: str
    startup_timeout_seconds: int = 25


def _creation_flags() -> int:
    if os.name != "nt":
        return 0
    return (
        getattr(subprocess, "CREATE_NO_WINDOW", 0)
        | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    )


def _normalized_path(value) -> str:
    return str(value or "").replace("/", "\\").casefold()


def _list_windows_processes() -> list:
    script = (
        "$names=@('python.exe','pythonw.exe');"
        "Get-CimInstance Win32_Process | "
        "Where-Object { $names -contains $_.Name } | "
        "Select-Object Name,ProcessId,CommandLine | ConvertTo-Json -Compress"
    )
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
        timeout=8,
        creationflags=_creation_flags(),
        check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError("process_listing_failed")
    raw = (completed.stdout or "").strip()
    if not raw:
        return []
    payload = json.loads(raw)
    if isinstance(payload, dict):
        payload = [payload]
    if not isinstance(payload, list):
        raise RuntimeError("process_listing_invalid")
    records = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        try:
            pid = int(item.get("ProcessId") or 0)
        except (TypeError, ValueError):
            pid = 0
        records.append(SimpleNamespace(
            name=str(item.get("Name") or ""),
            pid=pid,
            command_line=str(item.get("CommandLine") or ""),
        ))
    return records


def _terminate_process(pid: int) -> None:
    completed = subprocess.run(
        ["taskkill", "/PID", str(int(pid)), "/T", "/F"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=10,
        creationflags=_creation_flags(),
        check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError("process_termination_failed")


def _health_url(url: str) -> dict:
    try:
        with urllib.request.urlopen(url, timeout=3) as response:
            payload = json.loads(
                response.read().decode("utf-8", errors="replace")
            )
            return {
                "ok": int(response.status) == 200
                and bool(payload.get("ok")),
                "http_status": int(response.status),
                "payload": payload,
            }
    except Exception as exc:
        return {
            "ok": False,
            "error": type(exc).__name__,
            "detail": str(exc)[:200],
        }


class RegisteredServiceController:
    """只允许执行版本化登记的服务重启。"""

    def __init__(
        self,
        project_root,
        *,
        process_lister=None,
        process_terminator=None,
        launcher=None,
        health_probe=None,
        sleep=None,
        registrations=None,
    ):
        self.project_root = Path(project_root).resolve()
        backend_script = (
            self.project_root
            / "agent-workspace"
            / "backend"
            / "server.py"
        ).resolve()
        defaults = {
            "agent_backend": ServiceRegistration(
                service_id="agent_backend",
                script=backend_script,
                arguments=("--port", "8765"),
                health_url="http://127.0.0.1:8765/api/health",
            ),
        }
        self.registrations = dict(registrations or defaults)
        self.process_lister = process_lister or _list_windows_processes
        self.process_terminator = (
            process_terminator or _terminate_process
        )
        self.launcher = launcher or self._launch
        self.health_probe = health_probe or (
            lambda service_id: self._default_health(service_id)
        )
        self.sleep = sleep or time.sleep

    def _registration(self, service_id) -> ServiceRegistration:
        registration = self.registrations.get(str(service_id or ""))
        if registration is None:
            raise ValueError("service_not_registered")
        return registration

    def is_registered(self, service_id) -> bool:
        return str(service_id or "") in self.registrations

    def _default_health(self, service_id):
        registration = self._registration(service_id)
        return _health_url(registration.health_url)

    def health(self, service_id):
        registration = self._registration(service_id)
        result = dict(self.health_probe(registration.service_id) or {})
        result.setdefault("service_id", registration.service_id)
        return result

    def _matching_processes(self, registration):
        marker = _normalized_path(registration.script)
        matches = []
        for record in self.process_lister() or ():
            name = str(getattr(record, "name", "") or "").casefold()
            command = _normalized_path(
                getattr(record, "command_line", "")
            )
            try:
                pid = int(getattr(record, "pid", 0) or 0)
            except (TypeError, ValueError):
                pid = 0
            if (
                name in {"python.exe", "pythonw.exe"}
                and pid > 0
                and marker in command
            ):
                matches.append(record)
        return matches

    def _launch(self, service_id):
        registration = self._registration(service_id)
        if not registration.script.is_file():
            raise FileNotFoundError(str(registration.script))
        process = subprocess.Popen(
            [
                str(Path(sys.executable).resolve()),
                "-X",
                "utf8",
                str(registration.script),
                *registration.arguments,
            ],
            cwd=str(self.project_root),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=_creation_flags(),
            close_fds=True,
        )
        return int(process.pid)

    def restart(self, service_id, force=False):
        registration = self._registration(service_id)
        current = self.health(registration.service_id)
        if current.get("ok") and not force:
            return {
                "ok": True,
                "service_id": registration.service_id,
                "already_healthy": True,
                "health": current,
            }
        try:
            matches = self._matching_processes(registration)
            for record in matches:
                self.process_terminator(int(record.pid))
            pid = int(
                self.launcher(registration.service_id) or 0
            )
        except Exception as exc:
            return {
                "ok": False,
                "service_id": registration.service_id,
                "error": type(exc).__name__,
                "detail": str(exc)[:200],
            }
        deadline = time.monotonic() + registration.startup_timeout_seconds
        health = {}
        while time.monotonic() <= deadline:
            health = self.health(registration.service_id)
            if health.get("ok"):
                return {
                    "ok": True,
                    "service_id": registration.service_id,
                    "pid": pid,
                    "already_healthy": False,
                    "health": health,
                    "forced": bool(force),
                }
            self.sleep(0.5)
        return {
            "ok": False,
            "service_id": registration.service_id,
            "pid": pid,
            "error": "service_health_timeout",
            "health": health,
            "forced": bool(force),
        }


__all__ = [
    "REGISTERED_SERVICE_IDS",
    "RegisteredServiceController",
    "ServiceRegistration",
]
