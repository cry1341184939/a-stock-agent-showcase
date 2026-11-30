from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path


def _snapshot(root: Path) -> dict[str, str]:
    snapshot = {}
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        relative = path.relative_to(root).as_posix()
        if "__pycache__/" in relative or relative.endswith(".pyc"):
            continue
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        snapshot[relative] = digest
    return snapshot


class RepairSandbox:
    def __init__(self, root, *, executor_resolver=None):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.executor_resolver = executor_resolver or self._default_executor

    @staticmethod
    def _default_executor(name):
        if name == "python":
            return sys.executable
        return ""

    def resolve_write(self, value) -> Path:
        raw = str(value or "").strip()
        if not raw:
            raise ValueError("write_path_required")
        candidate = Path(raw)
        if not candidate.is_absolute():
            candidate = self.root / candidate
        candidate = candidate.resolve()
        if candidate != self.root and self.root not in candidate.parents:
            raise ValueError("path_outside_repair_root")
        return candidate

    def _resolve_cwd(self, value) -> Path:
        raw = str(value or ".")
        candidate = Path(raw)
        if not candidate.is_absolute():
            candidate = self.root / candidate
        candidate = candidate.resolve()
        if candidate != self.root and self.root not in candidate.parents:
            raise ValueError("path_outside_repair_root")
        if not candidate.is_dir():
            raise ValueError("cwd_not_found")
        return candidate

    def _environment(self) -> dict:
        allowed = {
            "PATH",
            "PATHEXT",
            "SYSTEMROOT",
            "WINDIR",
            "TEMP",
            "TMP",
            "USERPROFILE",
            "LOCALAPPDATA",
        }
        env = {
            key: value
            for key, value in os.environ.items()
            if key in allowed
        }
        env.update({
            "PYTHONIOENCODING": "utf-8",
            "PYTHONDONTWRITEBYTECODE": "1",
            "NO_PROXY": "*",
        })
        return env

    @staticmethod
    def _kill_tree(process) -> None:
        if process.poll() is not None:
            return
        if os.name == "nt":
            try:
                subprocess.run(
                    ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                    capture_output=True,
                    timeout=5,
                    check=False,
                )
            except Exception:
                process.kill()
        else:
            process.kill()

    def run(self, payload: dict) -> dict:
        if "command" in payload:
            raise ValueError("command_arguments_required")
        executor_id = str(payload.get("executor_id") or "").strip()
        arguments = payload.get("arguments")
        if not executor_id or not isinstance(arguments, list):
            raise ValueError("command_arguments_required")
        if payload.get("network"):
            return {
                "ok": False,
                "errors": ["network_not_allowed"],
                "changed_files": [],
            }
        executor = str(self.executor_resolver(executor_id) or "")
        if not executor:
            return {
                "ok": False,
                "errors": ["executor_not_allowed"],
                "changed_files": [],
            }
        cwd = self._resolve_cwd(payload.get("cwd") or ".")
        declared = {
            self.resolve_write(item).relative_to(self.root).as_posix()
            for item in payload.get("declared_writes") or []
        }
        timeout_seconds = max(1, int(payload.get("timeout_seconds") or 60))
        before = _snapshot(self.root)
        started = time.perf_counter()
        flags = 0
        if os.name == "nt":
            flags = getattr(
                subprocess,
                "CREATE_NEW_PROCESS_GROUP",
                0,
            )
        process = subprocess.Popen(
            [executor, *[str(item) for item in arguments]],
            cwd=str(cwd),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            shell=False,
            env=self._environment(),
            creationflags=flags,
        )
        timed_out = False
        try:
            stdout, stderr = process.communicate(timeout=timeout_seconds)
        except subprocess.TimeoutExpired:
            timed_out = True
            self._kill_tree(process)
            stdout, stderr = process.communicate()
        after = _snapshot(self.root)
        changed = sorted({
            path
            for path in set(before) | set(after)
            if before.get(path) != after.get(path)
        })
        errors = []
        if timed_out:
            errors.append("timeout")
        if int(process.returncode or 0) != 0 and not timed_out:
            errors.append("nonzero_exit")
        undeclared = [
            path for path in changed
            if path not in declared
        ]
        if undeclared:
            errors.append("undeclared_write")
        return {
            "ok": not errors,
            "exit_code": int(process.returncode or 0),
            "stdout": (stdout or "")[-4000:],
            "stderr": (stderr or "")[-4000:],
            "changed_files": changed,
            "undeclared_files": undeclared,
            "errors": errors,
            "duration_ms": round(
                (time.perf_counter() - started) * 1000,
                2,
            ),
            "finished_at": datetime.now().astimezone().isoformat(
                timespec="seconds"
            ),
        }


__all__ = ["RepairSandbox"]
