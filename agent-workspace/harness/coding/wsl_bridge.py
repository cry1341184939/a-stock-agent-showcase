from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import uuid


MAX_RESPONSE_BYTES = 128 * 1024 * 1024


class WslSandboxClient:
    def __init__(
        self,
        *,
        runner=None,
        distro=None,
        user=None,
        worker_path=None,
        python_path=None,
        default_timeout=900,
    ):
        self.distro = str(
            distro
            or os.environ.get("A_STOCK_CODING_WSL_DISTRO")
            or "astock-coding-lab"
        )
        self.user = str(
            user
            or os.environ.get("A_STOCK_CODING_WSL_USER")
            or "astock"
        )
        self.worker_path = str(
            worker_path
            or os.environ.get("A_STOCK_CODING_WSL_WORKER")
            or "/opt/astock-coding/worker.py"
        )
        self.python_path = str(
            python_path
            or os.environ.get("A_STOCK_CODING_WSL_PYTHON")
            or "/usr/bin/python3"
        )
        self.runner = runner or self._default_runner
        self.default_timeout = max(1, int(default_timeout))

    def _argv(self):
        return [
            "wsl.exe",
            "-d",
            self.distro,
            "--user",
            self.user,
            "--",
            self.python_path,
            self.worker_path,
        ]

    @staticmethod
    def _default_runner(argv, input_bytes, timeout):
        return subprocess.run(
            argv,
            input=input_bytes,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            check=False,
            shell=False,
        )

    def _call(self, payload, timeout=None):
        request = dict(payload or {})
        request["request_id"] = "wsl_" + uuid.uuid4().hex
        raw = json.dumps(
            request,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        if len(raw) > MAX_RESPONSE_BYTES:
            raise ValueError("wsl_request_too_large")
        completed = self.runner(
            self._argv(),
            raw,
            float(timeout or self.default_timeout),
        )
        stdout = bytes(completed.stdout or b"")
        stderr = bytes(completed.stderr or b"")
        if len(stdout) > MAX_RESPONSE_BYTES:
            raise ValueError("wsl_response_too_large")
        if int(completed.returncode) != 0:
            raise RuntimeError(
                "wsl_worker_failed:{}".format(
                    stderr.decode("utf-8", errors="replace")[:300]
                )
            )
        try:
            response = json.loads(stdout.decode("utf-8"))
        except Exception as exc:
            raise RuntimeError("wsl_worker_protocol_error") from exc
        if not isinstance(response, dict):
            raise RuntimeError("wsl_worker_protocol_error")
        return response

    def health(self):
        try:
            return self._call({"action": "health"}, timeout=60)
        except Exception as exc:
            return {
                "ok": False,
                "status": "unavailable",
                "error": type(exc).__name__,
                "detail": str(exc)[:300],
            }

    def bootstrap(self, mission_id, archive_bytes, allowed_paths):
        return self._call(
            {
                "action": "bootstrap",
                "mission_id": str(mission_id),
                "archive_b64": base64.b64encode(
                    bytes(archive_bytes)
                ).decode("ascii"),
                "allowed_paths": list(allowed_paths or []),
            },
            timeout=900,
        )

    def tool(self, mission_id, tool_name, arguments, timeout=900):
        return self._call(
            {
                "action": "tool",
                "mission_id": str(mission_id),
                "tool_name": str(tool_name),
                "arguments": dict(arguments or {}),
            },
            timeout=timeout,
        )

    def collect(self, mission_id):
        return self._call(
            {
                "action": "collect",
                "mission_id": str(mission_id),
            },
            timeout=900,
        )

    def cleanup(self, mission_id, discard=False):
        return self._call(
            {
                "action": "cleanup",
                "mission_id": str(mission_id),
                "discard": bool(discard),
            },
            timeout=600,
        )

    def available(self):
        return bool(shutil.which("wsl.exe"))


__all__ = ["MAX_RESPONSE_BYTES", "WslSandboxClient"]
