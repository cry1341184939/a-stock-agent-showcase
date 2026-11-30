"""ResearchIngestService：tools/research_cli.py ingest 的固定 argv 安全适配器。

本模块只负责把指定批次目录下的 video_*.json 文件逐个交给研究入库 CLI，
调用参数完全固定，调用方无法覆盖数据库路径、追加 CLI 参数或注入 shell 命令。
"""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

_MAX_FILES = 50
_MAX_STDERR_CHARS = 500
_TIMEOUT_SECONDS = 900


class ResearchIngestService:
    """按固定 argv 逐个调用研究入库 CLI 的服务。"""

    def __init__(self, project_root, python_executable=None, runner=None):
        self.project_root = Path(project_root).resolve()
        self.python_executable = str(python_executable) if python_executable else sys.executable
        self._runner = runner

    def _invoke_runner(self, argv):
        """调用 runner；默认在调用时才解析为 subprocess.run。"""
        runner = self._runner if self._runner is not None else subprocess.run
        return runner(
            argv,
            shell=False,
            capture_output=True,
            text=True,
            timeout=_TIMEOUT_SECONDS,
        )

    def _build_argv(self, video_file):
        return [
            self.python_executable,
            "-X",
            "utf8",
            str(self.project_root / "tools" / "research_cli.py"),
            "--db",
            str(self.project_root / "research" / "knowledge.db"),
            "ingest",
            "--input",
            str(video_file),
        ]

    def _packet_skip_reason(self, video_file):
        try:
            payload = json.loads(video_file.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            return "invalid_json"
        if not isinstance(payload, dict):
            return "invalid_packet"
        if payload.get("ok") is False:
            return "extract_failed"
        if payload.get("evidence_complete") is False:
            return "evidence_incomplete"
        return ""

    def ingest_directory(self, batch_dir):
        batch_path = Path(batch_dir).resolve()
        inbox_root = (self.project_root / "research" / "inbox").resolve()
        if not batch_path.is_relative_to(inbox_root):
            raise ValueError("research_ingest_batch_outside_inbox")

        files = sorted({
            path.resolve()
            for path in batch_path.glob("video_*.json")
            if path.is_file()
        })
        if len(files) > _MAX_FILES:
            raise ValueError("research_ingest_too_many_files")

        batch_id = batch_path.name
        # 只记录真正进入过 runner 调用的文件；尚未执行的后续文件绝不纳入。
        attempted_files = []
        successful_files = []
        failures = []
        ingested_count = 0

        for video_file in files:
            skip_reason = self._packet_skip_reason(video_file)
            if skip_reason:
                failures.append({
                    "file": video_file.name,
                    "kind": "skipped_packet",
                    "reason": skip_reason,
                })
                continue

            attempted_files.append(video_file.name)
            argv = self._build_argv(video_file)

            try:
                completed = self._invoke_runner(argv)
            except Exception as exc:  # fail closed：只泄漏文件名与异常类型名
                failures.append({
                    "file": video_file.name,
                    "kind": "runner_exception",
                    "reason": "{0}: {1}".format(
                        video_file.name,
                        type(exc).__name__,
                    ),
                })
                continue

            returncode = getattr(completed, "returncode", None)
            if returncode != 0:
                stderr = getattr(completed, "stderr", "")
                if stderr is None:
                    stderr = ""
                if not isinstance(stderr, str):
                    stderr = str(stderr)
                failures.append({
                    "file": video_file.name,
                    "kind": "cli_failed",
                    "reason": "{0}: {1}".format(
                        video_file.name,
                        stderr[:_MAX_STDERR_CHARS],
                    ),
                })
                continue

            ingested_count += 1
            successful_files.append(video_file.name)

        result = {
            "ok": True,
            "batch_id": batch_id,
            "video_files": list(attempted_files),
            "ingested_count": ingested_count,
            "error_count": len(failures),
        }
        if not failures:
            return result

        first_failure = failures[0]
        first_error = str(
            first_failure.get("reason") or "research_ingest_failed"
        )
        first_file = str(first_failure.get("file") or "")
        if first_file and not first_error.startswith(first_file + ":"):
            first_error = first_file + ": " + first_error
        result.update({
            "ok": ingested_count > 0,
            "partial": ingested_count > 0,
            "successful_files": list(successful_files),
            "failures": list(failures),
            "error": first_error,
        })
        return result


class ResearchIngestAgentRuntime:
    """把研究入库服务接入 Supervisor Agent Runtime。"""

    def __init__(self, service):
        self.service = service

    def _timestamp(self):
        return datetime.now().astimezone().isoformat(timespec="seconds")

    def _error(self, agent_id, message):
        now = self._timestamp()
        return {
            "agent_id": agent_id,
            "error": {
                "code": "research_ingest_failed",
                "message": str(message or "研究入库失败")[:500],
            },
            "heartbeat_at": now,
            "last_progress_at": now,
        }

    def run(self, agent_id, contract):
        contract = contract if isinstance(contract, dict) else {}
        inputs = contract.get("inputs")
        inputs = inputs if isinstance(inputs, dict) else {}
        batch_dir = (
            inputs.get("output_dir")
            or inputs.get("outputDir")
            or ""
        )
        if not str(batch_dir or "").strip():
            yield self._error(
                agent_id,
                "缺少研究入库批次目录",
            )
            return
        try:
            service_result = self.service.ingest_directory(batch_dir)
        except Exception as exc:
            yield self._error(
                agent_id,
                "研究入库异常：" + type(exc).__name__,
            )
            return
        service_result = (
            dict(service_result)
            if isinstance(service_result, dict)
            else {}
        )
        if not service_result.get("ok"):
            yield self._error(
                agent_id,
                service_result.get("error")
                or "研究入库返回失败",
            )
            return
        batch_id = str(
            service_result.get("batch_id")
            or Path(str(batch_dir)).name
        )
        success_count = int(
            service_result.get("ingested_count") or 0
        )
        error_count = int(
            service_result.get("error_count") or 0
        )
        now = self._timestamp()
        yield {
            "agent_id": agent_id,
            "stage": "completed",
            "current_step": "研究证据正式入库完成",
            "progress_signature": "completed",
            "heartbeat_at": now,
            "last_progress_at": now,
            "result": {
                "status": "succeeded",
                "artifact_type": "research_ingest_result",
                "artifact_content": service_result,
                "evidence_refs": [
                    "research/inbox/" + batch_id,
                ],
                "summary": (
                    "研究证据正式入库完成：成功 {} 个，失败 {} 个。".format(
                        success_count,
                        error_count,
                    )
                ),
            },
        }


__all__ = [
    "ResearchIngestAgentRuntime",
    "ResearchIngestService",
]
