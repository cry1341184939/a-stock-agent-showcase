from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from .contracts import canonical_json, utc_now
from .service import ALL_COMMANDS, MemoryService


AGENT_WORKSPACE_ROOT = Path(__file__).resolve().parents[2]
INTERNAL_COMMANDS = frozenset({
    "memory_migration_preview",
    "memory_migration_confirm",
})
WORKER_COMMANDS = ALL_COMMANDS | INTERNAL_COMMANDS


def default_memory_db():
    appdata = Path(
        os.environ.get(
            "APPDATA",
            str(Path.home() / "AppData" / "Roaming"),
        )
    )
    configured = os.environ.get("A_STOCK_MEMORY_DB")
    if configured:
        return Path(configured).expanduser().resolve()
    return (
        appdata
        / "agent-workspace"
        / "workspace-data"
        / "memory.db"
    ).resolve()


class MemoryAdapter:
    def __init__(
        self,
        *,
        db_path=None,
        interpreter=None,
        worker_script=None,
        runner=None,
        timeout_seconds=2.0,
        max_stdout_bytes=4 * 1024 * 1024,
        environment=None,
    ):
        self.db_path = Path(db_path or default_memory_db()).resolve()
        self.interpreter = str(
            interpreter
            or os.environ.get("A_STOCK_MEMORY_PYTHON")
            or self._default_interpreter()
        )
        self.worker_script = Path(
            worker_script
            or AGENT_WORKSPACE_ROOT
            / "protocol_runtime"
            / "memory_worker.py"
        ).resolve()
        self.runner = runner or self._subprocess_runner
        self.timeout_seconds = max(0.05, float(timeout_seconds))
        self.max_stdout_bytes = max(256, int(max_stdout_bytes))
        self.environment = dict(environment or {})

    @staticmethod
    def _default_interpreter():
        candidates = [
            AGENT_WORKSPACE_ROOT
            / ".protocol-runtime"
            / "Scripts"
            / "python.exe",
            AGENT_WORKSPACE_ROOT
            / ".protocol-runtime"
            / "bin"
            / "python",
        ]
        for candidate in candidates:
            if candidate.exists():
                return str(candidate)
        return sys.executable

    @property
    def command(self):
        return [
            str(self.interpreter),
            str(self.worker_script),
            "--db",
            str(self.db_path),
        ]

    def _subprocess_runner(self, command, input_text, timeout):
        env = os.environ.copy()
        env.update(self.environment)
        env["A_STOCK_MEMORY_DB"] = str(self.db_path)
        current = env.get("PYTHONPATH", "")
        root = str(AGENT_WORKSPACE_ROOT)
        env["PYTHONPATH"] = (
            root if not current else root + os.pathsep + current
        )
        return subprocess.run(
            command,
            input=input_text.encode("utf-8"),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            check=False,
            env=env,
            cwd=str(AGENT_WORKSPACE_ROOT),
        )

    @staticmethod
    def _error(code, message, **details):
        return {
            "ok": False,
            "error": {
                "code": str(code),
                "message": str(message),
                "details": dict(details),
            },
        }

    def _run_worker(self, payload, timeout=None):
        payload = dict(payload or {})
        command = str(payload.get("command") or "")
        if command not in WORKER_COMMANDS:
            return self._error(
                "memory_command_forbidden",
                "记忆命令未登记",
            )
        timeout_value = float(
            timeout
            if timeout is not None
            else self.timeout_seconds
        )
        try:
            completed = self.runner(
                self.command,
                canonical_json(payload),
                timeout_value,
            )
        except subprocess.TimeoutExpired:
            return self._error(
                "memory_timeout",
                "记忆服务执行超时",
            )
        except FileNotFoundError as exc:
            return self._error(
                "memory_runtime_unavailable",
                "记忆运行环境不可用",
                errorType=type(exc).__name__,
            )
        except (PermissionError, OSError) as exc:
            return self._error(
                "memory_runtime_unavailable",
                "记忆运行环境不可用",
                errorType=type(exc).__name__,
            )

        stdout = getattr(completed, "stdout", "")
        stderr = getattr(completed, "stderr", "")
        if isinstance(stdout, bytes):
            stdout_bytes = stdout
            stdout_text = stdout.decode("utf-8", errors="replace")
        else:
            stdout_text = str(stdout or "")
            stdout_bytes = stdout_text.encode("utf-8")
        if isinstance(stderr, bytes):
            stderr_text = stderr.decode("utf-8", errors="replace")
        else:
            stderr_text = str(stderr or "")
        if len(stdout_bytes) > self.max_stdout_bytes:
            return self._error(
                "memory_response_too_large",
                "记忆服务响应超过大小限制",
                maxBytes=self.max_stdout_bytes,
            )
        if int(getattr(completed, "returncode", 1)) != 0:
            return self._error(
                "memory_worker_exit_nonzero",
                "记忆子进程异常退出",
                returncode=int(getattr(completed, "returncode", 1)),
                stderr=stderr_text[-4096:],
            )
        try:
            response = json.loads(stdout_text)
        except (TypeError, ValueError):
            return self._error(
                "invalid_memory_response",
                "记忆服务未返回合法 JSON",
                stderr=stderr_text[-4096:],
            )
        if not isinstance(response, dict):
            return self._error(
                "invalid_memory_response",
                "记忆服务响应结构非法",
            )
        return response

    def dispatch(self, command, payload=None, timeout=None):
        return self._run_worker(
            {
                "command": str(command or ""),
                "payload": dict(payload or {}),
            },
            timeout=timeout,
        )

    def health(self):
        return self.dispatch("memory_health")

    def metrics(self):
        return self.dispatch("memory_get_metrics")

    def search(
        self,
        *,
        scope,
        query,
        limit=10,
        scopes=None,
        trust_levels=None,
        since="",
        until="",
    ):
        return self.dispatch(
            "memory_search",
            {
                "scope": scope,
                "scopes": scopes or [],
                "query": query,
                "limit": limit,
                "trust_levels": trust_levels or [],
                "since": since,
                "until": until,
            },
        )

    def recover_session(
        self,
        *,
        scope,
        session_id="",
        conversation_id="",
        limit=10,
    ):
        return self.dispatch(
            "memory_recover_session",
            {
                "scope": scope,
                "session_id": session_id,
                "conversation_id": conversation_id,
                "limit": limit,
            },
        )

    def _degraded_context(self, reason):
        return {
            "ok": True,
            "working_state": {},
            "episodes": [],
            "facts": [],
            "candidates": [],
            "graph": {
                "nodes": [],
                "edges": [],
                "truncated": False,
            },
            "source_refs": [],
            "budget": {
                "chars": 0,
                "max_chars": 12000,
                "truncated": False,
            },
            "memory_status": {
                "enabled": False,
                "status": "degraded",
                "reason": str(reason or "memory_unavailable"),
                "observed_at": utc_now(),
            },
        }

    def context(
        self,
        *,
        scope,
        session_id="",
        conversation_id="",
        query="",
        episode_limit=8,
        max_chars=12000,
        entity_id="",
        entity_name="",
    ):
        result = self.dispatch(
            "memory_get_context",
            {
                "scope": scope,
                "session_id": session_id,
                "conversation_id": conversation_id,
                "query": query,
                "episode_limit": episode_limit,
                "max_chars": max_chars,
                "entity_id": entity_id,
                "entity_name": entity_name,
            },
        )
        if not result.get("ok"):
            error = dict(result.get("error") or {})
            return self._degraded_context(
                error.get("code") or "memory_unavailable"
            )
        data = dict(result.get("data") or {})
        data["ok"] = True
        data["memory_status"] = {
            "enabled": True,
            "status": "ok",
            "observed_at": utc_now(),
            **dict(data.get("memory_status") or {}),
        }
        return data

    def write_episode(self, **payload):
        return self.dispatch("memory_write_episode", payload)

    def update_working_state(self, **payload):
        return self.dispatch(
            "memory_update_working_state",
            payload,
        )

    def upsert_structured_candidate(self, **payload):
        return self.dispatch(
            "memory_upsert_structured_candidate",
            payload,
        )

    def link(self, **payload):
        return self.dispatch("memory_link", payload)

    def promote_candidate(self, **payload):
        return self.dispatch(
            "memory_promote_candidate",
            payload,
        )

    def request_forget(self, **payload):
        return self.dispatch("memory_request_forget", payload)

    def preview_migration(self, **payload):
        return self.dispatch("memory_migration_preview", payload)

    def confirm_migration(self, **payload):
        return self.dispatch("memory_migration_confirm", payload)


__all__ = [
    "MemoryAdapter",
    "default_memory_db",
]
