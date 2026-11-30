from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

from harness.contracts import canonical_json
from .protocol_contracts import (
    McpToolDescriptor,
    ProtocolErrorEnvelope,
    map_a2a_state,
    protocol_error,
)
from .protocol_schema import (
    schema_hash,
    validate_safe_schema,
)
from .protocol_store import ProtocolStore
from .providers import ProviderManifest
from .security_store import SecurityStore
from .tool_broker import ToolManifest


AGENT_WORKSPACE_ROOT = Path(__file__).resolve().parents[2]
ALLOWED_WORKER_COMMANDS = {
    "status",
    "mcp.discover",
    "mcp.call",
    "a2a.discover",
    "a2a.send",
    "a2a.get",
    "a2a.cancel",
}


class ProtocolGateway:
    def __init__(
        self,
        root,
        *,
        security_store=None,
        interpreter=None,
        worker_script=None,
        runner=None,
        timeout_seconds=60.0,
        max_stdout_bytes=4 * 1024 * 1024,
        environment=None,
    ):
        self.root = Path(root)
        self.security_store = (
            security_store or SecurityStore(self.root)
        )
        self.store = ProtocolStore(self.security_store)
        self.interpreter = str(
            interpreter
            or os.environ.get("A_STOCK_PROTOCOL_PYTHON")
            or self._default_interpreter()
        )
        self.worker_script = Path(
            worker_script
            or AGENT_WORKSPACE_ROOT / "protocol_runtime" / "worker.py"
        )
        self.runner = runner or self._subprocess_runner
        self.timeout_seconds = float(timeout_seconds)
        self.max_stdout_bytes = int(max_stdout_bytes)
        self.environment = dict(environment or {})

    def _default_interpreter(self):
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
        ]

    def _subprocess_runner(self, command, input_text, timeout):
        env = os.environ.copy()
        env.update(self.environment)
        current_python_path = env.get("PYTHONPATH", "")
        prefix = str(AGENT_WORKSPACE_ROOT)
        env["PYTHONPATH"] = (
            prefix
            if not current_python_path
            else prefix + os.pathsep + current_python_path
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

    def _error_result(self, error):
        return {
            "ok": False,
            "error": error.to_dict(),
        }

    def _run_worker(self, payload, timeout=None):
        payload = dict(payload or {})
        command_name = str(payload.get("command") or "")
        if command_name not in ALLOWED_WORKER_COMMANDS:
            return self._error_result(
                protocol_error(
                    origin="protocol",
                    protocol="internal",
                    code="worker_command_forbidden",
                    message="协议 Worker 命令未登记",
                )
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
            return self._error_result(
                protocol_error(
                    origin="transport",
                    protocol="internal",
                    code="protocol_worker_timeout",
                    message="协议 Worker 执行超时",
                    retryable=True,
                    recovery_action="retry_same_idempotency",
                )
            )
        except (FileNotFoundError, PermissionError, OSError) as exc:
            return self._error_result(
                protocol_error(
                    origin="transport",
                    protocol="internal",
                    code="protocol_runtime_unavailable",
                    message="协议运行环境不可用",
                    details={"errorType": type(exc).__name__},
                )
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
            return self._error_result(
                protocol_error(
                    origin="protocol",
                    protocol="internal",
                    code="protocol_response_too_large",
                    message="协议 Worker 返回超过大小限制",
                    details={"maxBytes": self.max_stdout_bytes},
                )
            )
        if int(getattr(completed, "returncode", 1)) != 0:
            return self._error_result(
                protocol_error(
                    origin="transport",
                    protocol="internal",
                    code="protocol_worker_exit_nonzero",
                    message="协议 Worker 异常退出",
                    details={
                        "returncode": int(completed.returncode),
                        "stderr": stderr_text[-4096:],
                    },
                )
            )
        try:
            response = json.loads(stdout_text)
        except (TypeError, ValueError):
            return self._error_result(
                protocol_error(
                    origin="protocol",
                    protocol="internal",
                    code="invalid_protocol_worker_response",
                    message="协议 Worker 未返回合法 JSON",
                    details={"stderr": stderr_text[-4096:]},
                )
            )
        if not isinstance(response, dict):
            return self._error_result(
                protocol_error(
                    origin="protocol",
                    protocol="internal",
                    code="invalid_protocol_worker_response",
                    message="协议 Worker 返回结构非法",
                )
            )
        if response.get("ok") is False:
            error = response.get("error")
            if not isinstance(error, dict):
                return self._error_result(
                    protocol_error(
                        origin="protocol",
                        protocol="internal",
                        code="invalid_protocol_error",
                        message="协议 Worker 错误结构非法",
                    )
                )
            try:
                normalized = ProtocolErrorEnvelope(
                    origin=str(error.get("origin") or "protocol"),
                    protocol=str(error.get("protocol") or "internal"),
                    code=str(error.get("code") or "protocol_error"),
                    message=str(error.get("message") or ""),
                    retryable=bool(error.get("retryable")),
                    recovery_action=str(
                        error.get("recovery_action") or "stop"
                    ),
                    wire_code=error.get("wire_code"),
                    server_id=str(error.get("server_id") or ""),
                    tool_name=str(error.get("tool_name") or ""),
                    task_id=str(error.get("task_id") or ""),
                    request_id=str(error.get("request_id") or ""),
                    trace_id=str(error.get("trace_id") or ""),
                    retry_after_ms=error.get("retry_after_ms"),
                    details=dict(error.get("details") or {}),
                    error_id=str(error.get("error_id") or ""),
                )
            except ValueError:
                normalized = protocol_error(
                    origin="protocol",
                    protocol="internal",
                    code="invalid_protocol_error",
                    message="协议 Worker 错误结构非法",
                )
            return self._error_result(normalized)
        return response

    def status(self):
        started = time.monotonic()
        result = self._run_worker({"command": "status"}, timeout=10)
        duration = (time.monotonic() - started) * 1000
        status = "ok" if result.get("ok") else "failed"
        self.store.record_event(
            protocol="internal",
            kind="worker_status",
            status=status,
            duration_ms=duration,
            error_code=(
                ""
                if result.get("ok")
                else result["error"]["code"]
            ),
            origin=(
                ""
                if result.get("ok")
                else result["error"]["origin"]
            ),
        )
        return result

    def discover_mcp(self, spec):
        started = time.monotonic()
        if spec.transport == "stdio":
            stdio_error = self._validate_stdio_scope(spec)
            if stdio_error is not None:
                self._record_error(
                    "mcp",
                    "discovery",
                    spec.server_id,
                    self._error_result(stdio_error),
                    (time.monotonic() - started) * 1000,
                )
                return self._error_result(stdio_error)
        result = self._run_worker(
            {
                "command": "mcp.discover",
                "server": spec.worker_payload(),
            },
            timeout=spec.timeout_seconds,
        )
        duration = (time.monotonic() - started) * 1000
        if not result.get("ok"):
            self._record_error(
                "mcp",
                "discovery",
                spec.server_id,
                result,
                duration,
            )
            return result
        data = dict(result.get("data") or {})
        try:
            tools = self._normalize_mcp_tools(
                spec,
                list(data.get("tools") or []),
            )
            missing = set(spec.trusted_tools) - {
                item.remote_name for item in tools
            }
            if missing:
                raise ValueError(
                    "trusted_tool_missing:" + ",".join(sorted(missing))
                )
        except ValueError as exc:
            error = protocol_error(
                origin="schema",
                protocol="mcp",
                code=str(exc),
                message="MCP 工具发现或 Schema 校验失败",
                server_id=spec.server_id,
            )
            self._record_error(
                "mcp",
                "discovery",
                spec.server_id,
                self._error_result(error),
                duration,
            )
            return self._error_result(error)
        fingerprint_payload = {
            "negotiated_version": str(
                data.get("negotiated_version") or ""
            ),
            "tools": [
                {
                    "name": item.remote_name,
                    "input_schema_hash": item.input_schema_hash,
                    "output_schema_hash": item.output_schema_hash,
                }
                for item in tools
            ],
        }
        observed = self.store.observe_discovery(
            "mcp",
            spec.server_id,
            fingerprint_payload,
        )
        if observed["status"] == "schema_drift_blocked":
            error = protocol_error(
                origin="schema",
                protocol="mcp",
                code="schema_drift_blocked",
                message="MCP 工具 Schema 漂移，已隔离",
                server_id=spec.server_id,
            )
            self._record_error(
                "mcp",
                "discovery",
                spec.server_id,
                self._error_result(error),
                duration,
            )
            return self._error_result(error)
        self.store.record_event(
            protocol="mcp",
            kind="discovery",
            status="succeeded",
            resource_id=spec.server_id,
            duration_ms=duration,
            details={
                "tool_count": len(tools),
                "negotiated_version": fingerprint_payload[
                    "negotiated_version"
                ],
            },
        )
        return {
            "ok": True,
            "protocol": "mcp",
            "server_id": spec.server_id,
            "server_info": dict(data.get("server_info") or {}),
            "negotiated_version": fingerprint_payload[
                "negotiated_version"
            ],
            "tools": [item.to_dict() for item in tools],
            "discovery_status": observed["status"],
            "duration_ms": round(duration, 3),
        }

    def _validate_stdio_scope(self, spec):
        allowed_commands = set()
        for value in (
            self.interpreter,
            sys.executable,
            self._default_interpreter(),
        ):
            try:
                allowed_commands.add(str(Path(value).resolve()).lower())
            except OSError:
                continue
        command = str(Path(spec.stdio_command).resolve()).lower()
        if command not in allowed_commands:
            return protocol_error(
                origin="policy",
                protocol="mcp",
                code="stdio_command_not_allowed",
                message="stdio命令必须是已批准的协议Python解释器",
                server_id=spec.server_id,
            )
        if not spec.stdio_args:
            return protocol_error(
                origin="policy",
                protocol="mcp",
                code="stdio_script_not_allowed",
                message="stdio必须指定协议运行目录内的脚本",
                server_id=spec.server_id,
            )
        script = Path(spec.stdio_args[0])
        runtime_root = (AGENT_WORKSPACE_ROOT / "protocol_runtime").resolve()
        try:
            resolved = script.resolve(strict=True)
            resolved.relative_to(runtime_root)
        except (OSError, ValueError):
            return protocol_error(
                origin="policy",
                protocol="mcp",
                code="stdio_script_not_allowed",
                message="stdio脚本必须位于协议运行目录",
                server_id=spec.server_id,
            )
        return None

    def _normalize_mcp_tools(self, spec, raw_tools):
        result = []
        trusted = set(spec.trusted_tools)
        for raw in raw_tools:
            if not isinstance(raw, dict):
                raise ValueError("invalid_mcp_tool_descriptor")
            name = str(
                raw.get("name") or raw.get("remote_name") or ""
            ).strip()
            if name not in trusted:
                continue
            annotations = dict(raw.get("annotations") or {})
            if annotations.get("readOnlyHint") is False:
                raise ValueError("tool_declared_not_read_only")
            input_schema = dict(
                raw.get("input_schema")
                or {"type": "object", "additionalProperties": True}
            )
            output_schema = dict(
                raw.get("output_schema")
                or {"type": "object", "additionalProperties": True}
            )
            validate_safe_schema(input_schema)
            validate_safe_schema(output_schema)
            result.append(
                McpToolDescriptor(
                    server_id=spec.server_id,
                    remote_name=name,
                    description=str(raw.get("description") or ""),
                    input_schema=input_schema,
                    output_schema=output_schema,
                    input_schema_hash=schema_hash(input_schema),
                    output_schema_hash=schema_hash(output_schema),
                    annotations=annotations,
                    read_only=True,
                )
            )
        return result

    def register_mcp_tools(
        self,
        broker,
        spec,
        discovery,
        *,
        required_capabilities,
        resource_domain="mcp",
        evidence_ids=(),
    ):
        if not discovery.get("ok"):
            return []
        provider_id = f"mcp:{spec.server_id}"
        try:
            broker.providers.get(provider_id)
        except KeyError:
            broker.providers.register(
                ProviderManifest(
                    provider_id=provider_id,
                    kind="model_context_protocol",
                    version=str(
                        discovery.get("negotiated_version")
                        or "unknown"
                    ),
                    description=str(spec.description or ""),
                    read_only=True,
                    metadata={
                        "server_id": spec.server_id,
                        "transport": spec.transport,
                    },
                )
            )
        registered = []
        for raw in discovery.get("tools") or ():
            descriptor = McpToolDescriptor(
                server_id=raw["server_id"],
                remote_name=raw["remote_name"],
                description=str(raw.get("description") or ""),
                input_schema=dict(raw.get("input_schema") or {}),
                output_schema=dict(raw.get("output_schema") or {}),
                input_schema_hash=str(
                    raw.get("input_schema_hash") or ""
                ),
                output_schema_hash=str(
                    raw.get("output_schema_hash") or ""
                ),
                annotations=dict(raw.get("annotations") or {}),
                read_only=True,
            )
            tool_name = descriptor.qualified_name
            existing = broker.get_manifest(tool_name)
            if existing is not None:
                registered.append(existing.to_dict())
                continue

            def executor(
                intent,
                *,
                current_spec=spec,
                current=descriptor,
            ):
                return self.call_mcp(
                    current_spec,
                    current,
                    dict(intent.inputs or {}),
                )

            manifest = broker.register(
                ToolManifest(
                    tool_name=tool_name,
                    version="mcp-" + descriptor.input_schema_hash[:10],
                    required_capabilities=tuple(required_capabilities),
                    resource_domain=str(resource_domain),
                    read_only=True,
                    idempotent=True,
                    evidence_ids=tuple(evidence_ids),
                    description=descriptor.description,
                    input_schema=descriptor.input_schema,
                    output_schema=descriptor.output_schema,
                    provider_id=provider_id,
                    provider_kind="model_context_protocol",
                    timeout_seconds=spec.timeout_seconds,
                    max_attempts=2,
                ),
                executor,
            )
            registered.append(manifest.to_dict())
        return registered

    def call_mcp(self, spec, descriptor, arguments):
        started = time.monotonic()
        result = self._run_worker(
            {
                "command": "mcp.call",
                "server": spec.worker_payload(),
                "tool_name": descriptor.remote_name,
                "arguments": dict(arguments or {}),
                "expected_input_schema_hash": (
                    descriptor.input_schema_hash
                ),
                "expected_output_schema_hash": (
                    descriptor.output_schema_hash
                ),
            },
            timeout=spec.timeout_seconds,
        )
        duration = (time.monotonic() - started) * 1000
        if not result.get("ok"):
            self._record_error(
                "mcp",
                "tool_call",
                spec.server_id,
                result,
                duration,
            )
            return result
        data = dict(result.get("data") or {})
        if data.get("is_error"):
            error = protocol_error(
                origin="tool",
                protocol="mcp",
                code="mcp_tool_execution_error",
                message="MCP 工具返回错误结果",
                server_id=spec.server_id,
                tool_name=descriptor.remote_name,
                details={
                    "content": list(data.get("content") or []),
                },
            )
            self._record_error(
                "mcp",
                "tool_call",
                spec.server_id,
                self._error_result(error),
                duration,
            )
            return {
                **data,
                "ok": False,
                "error_code": error.code,
            }
        self.store.record_event(
            protocol="mcp",
            kind="tool_call",
            status="succeeded",
            resource_id=spec.server_id,
            duration_ms=duration,
            details={"tool_name": descriptor.remote_name},
        )
        return {
            "ok": True,
            **data,
            "duration_ms": round(duration, 3),
        }

    def discover_a2a(self, spec):
        started = time.monotonic()
        result = self._run_worker(
            {
                "command": "a2a.discover",
                "agent": spec.worker_payload(),
            },
            timeout=spec.timeout_seconds,
        )
        duration = (time.monotonic() - started) * 1000
        if not result.get("ok"):
            self._record_error(
                "a2a",
                "discovery",
                spec.agent_id,
                result,
                duration,
            )
            return result
        data = dict(result.get("data") or {})
        card_hash = str(data.get("card_hash") or "")
        if not card_hash:
            error = protocol_error(
                origin="protocol",
                protocol="a2a",
                code="a2a_card_hash_missing",
                message="A2A Agent Card 缺少稳定哈希",
            )
            self._record_error(
                "a2a",
                "discovery",
                spec.agent_id,
                self._error_result(error),
                duration,
            )
            return self._error_result(error)
        if spec.expected_card_hash and (
            card_hash != spec.expected_card_hash
        ):
            error = protocol_error(
                origin="protocol",
                protocol="a2a",
                code="agent_card_drift_blocked",
                message="A2A Agent Card 已变化，拒绝沿用旧信任",
            )
            self._record_error(
                "a2a",
                "discovery",
                spec.agent_id,
                self._error_result(error),
                duration,
            )
            return self._error_result(error)
        if data.get("security_schemes"):
            error = protocol_error(
                origin="policy",
                protocol="a2a",
                code="a2a_authentication_not_supported",
                message="第一阶段不支持 A2A 认证代理",
            )
            self._record_error(
                "a2a",
                "discovery",
                spec.agent_id,
                self._error_result(error),
                duration,
            )
            return self._error_result(error)
        remote_skills = {
            str(item.get("id") or "")
            for item in data.get("skills") or ()
            if isinstance(item, dict)
        }
        allowed_tasks = set(spec.allowed_task_types)
        if not remote_skills.intersection(allowed_tasks):
            error = protocol_error(
                origin="policy",
                protocol="a2a",
                code="a2a_task_type_not_supported",
                message="A2A Agent未声明允许的任务类型",
                details={
                    "allowed": sorted(allowed_tasks),
                    "remote": sorted(remote_skills),
                },
            )
            self._record_error(
                "a2a",
                "discovery",
                spec.agent_id,
                self._error_result(error),
                duration,
            )
            return self._error_result(error)
        observed = self.store.observe_discovery(
            "a2a",
            spec.agent_id,
            {
                "card_hash": card_hash,
                "skills": list(data.get("skills") or []),
            },
        )
        if observed["status"] == "schema_drift_blocked":
            error = protocol_error(
                origin="protocol",
                protocol="a2a",
                code="agent_card_drift_blocked",
                message="A2A Agent Card 漂移，已隔离",
            )
            self._record_error(
                "a2a",
                "discovery",
                spec.agent_id,
                self._error_result(error),
                duration,
            )
            return self._error_result(error)
        self.store.record_event(
            protocol="a2a",
            kind="discovery",
            status="succeeded",
            resource_id=spec.agent_id,
            duration_ms=duration,
            details={"card_hash": card_hash},
        )
        return {
            "ok": True,
            "protocol": "a2a",
            "agent_id": spec.agent_id,
            **data,
            "duration_ms": round(duration, 3),
        }

    def register_a2a_provider(
        self,
        provider_registry,
        spec,
        discovery,
    ):
        if not discovery.get("ok"):
            return None
        provider_id = f"a2a:{spec.agent_id}"
        try:
            return provider_registry.get(provider_id)
        except KeyError:
            return provider_registry.register(
                ProviderManifest(
                    provider_id=provider_id,
                    kind="a2a",
                    version=str(
                        discovery.get("version")
                        or discovery.get("card_hash")
                        or "unknown"
                    )[:64],
                    description=str(
                        discovery.get("description") or ""
                    ),
                    read_only=True,
                    metadata={
                        "agent_id": spec.agent_id,
                        "base_url": spec.base_url,
                        "card_hash": str(
                            discovery.get("card_hash") or ""
                        ),
                        "allowed_task_types": list(
                            spec.allowed_task_types
                        ),
                    },
                )
            )

    def _a2a_command(self, command, spec, payload):
        started = time.monotonic()
        result = self._run_worker(
            {
                "command": command,
                "agent": spec.worker_payload(),
                **dict(payload or {}),
            },
            timeout=spec.timeout_seconds,
        )
        duration = (time.monotonic() - started) * 1000
        if not result.get("ok"):
            self._record_error(
                "a2a",
                "task",
                spec.agent_id,
                result,
                duration,
            )
            return result
        data = dict(result.get("data") or {})
        card_hash = str(data.get("card_hash") or "")
        if (
            spec.expected_card_hash
            and card_hash
            and card_hash != spec.expected_card_hash
        ):
            error = protocol_error(
                origin="protocol",
                protocol="a2a",
                code="agent_card_drift_blocked",
                message="A2A Agent Card 已变化，拒绝任务调用",
            )
            self._record_error(
                "a2a",
                "task",
                spec.agent_id,
                self._error_result(error),
                duration,
            )
            return self._error_result(error)
        task = dict(data.get("task") or {})
        internal_status = map_a2a_state(task.get("state"))
        task["internal_status"] = internal_status
        data["task"] = task
        self.store.record_event(
            protocol="a2a",
            kind="a2a_task",
            status=internal_status,
            resource_id=spec.agent_id,
            duration_ms=duration,
            details={
                "task_id": str(task.get("task_id") or ""),
                "state": str(task.get("state") or ""),
                "artifact_count": len(task.get("artifacts") or []),
            },
        )
        return {
            "ok": True,
            "protocol": "a2a",
            "agent_id": spec.agent_id,
            **data,
            "duration_ms": round(duration, 3),
        }

    def send_a2a(
        self,
        spec,
        *,
        text,
        message_id,
        context_id="",
        task_id="",
        data=None,
        run_id="",
        node_id="",
    ):
        if bool(run_id) != bool(node_id):
            return self._error_result(
                protocol_error(
                    origin="protocol",
                    protocol="a2a",
                    code="supervisor_link_requires_run_and_node",
                    message="A2A任务关联必须同时提供Run和Node",
                )
            )
        result = self._a2a_command(
            "a2a.send",
            spec,
            {
                "message_id": str(message_id or ""),
                "context_id": str(context_id or ""),
                "task_id": str(task_id or ""),
                "text": str(text or ""),
                "data": dict(data or {}),
            },
        )
        if not result.get("ok"):
            return result
        remote = dict(result.get("task") or {})
        link = {
            "link_id": "a2a_link_" + str(
                remote.get("task_id") or message_id
            ),
            "agent_id": spec.agent_id,
            "run_id": str(run_id or ""),
            "node_id": str(node_id or ""),
            "message_id": str(message_id or ""),
            "context_id": str(
                remote.get("context_id") or context_id or ""
            ),
            "task_id": str(remote.get("task_id") or ""),
            "state": str(remote.get("state") or ""),
            "internal_status": str(
                remote.get("internal_status")
                or "reconcile_required"
            ),
        }
        result["supervisor_link"] = self.store.save_task_link(link)
        return result

    def get_a2a(self, spec, task_id):
        existing = self.store.get_task_link(task_id)
        result = self._a2a_command(
            "a2a.get",
            spec,
            {"task_id": str(task_id or "")},
        )
        updated = self._update_task_link(result)
        if (
            existing
            and updated.get("ok")
            and existing.get("internal_status")
            in {"running", "paused"}
            and updated.get("task", {}).get("internal_status")
            != existing.get("internal_status")
        ):
            self.store.record_event(
                protocol="a2a",
                kind="a2a_resume",
                status=str(
                    updated["task"].get("internal_status") or ""
                ),
                resource_id=spec.agent_id,
                a2a_resume=True,
                details={"task_id": str(task_id or "")},
            )
        return updated

    def cancel_a2a(self, spec, task_id):
        result = self._a2a_command(
            "a2a.cancel",
            spec,
            {"task_id": str(task_id or "")},
        )
        return self._update_task_link(result)

    def _update_task_link(self, result):
        if not result.get("ok"):
            return result
        remote = dict(result.get("task") or {})
        task_id = str(remote.get("task_id") or "")
        if not task_id:
            return result
        existing = self.store.get_task_link(task_id)
        if existing is None:
            return result
        link = {
            **existing,
            "state": str(remote.get("state") or ""),
            "internal_status": str(
                remote.get("internal_status")
                or "reconcile_required"
            ),
        }
        result["supervisor_link"] = self.store.save_task_link(link)
        return result

    def protocol_status(self):
        runtime = self.status()
        return {
            "ok": True,
            "runtime": runtime,
            "servers": self.store.list_servers(),
            "recentEvents": self.store.list_events()[-20:],
        }

    def _record_error(
        self,
        protocol,
        kind,
        resource_id,
        result,
        duration_ms,
    ):
        error = dict(result.get("error") or {})
        origin = str(error.get("origin") or "")
        retryable = bool(error.get("retryable"))
        recovery_action = str(error.get("recovery_action") or "")
        terminal = (
            not retryable
            and origin in {"policy", "schema", "protocol"}
        )
        self.store.record_event(
            protocol=protocol,
            kind=kind,
            status="failed",
            resource_id=resource_id,
            duration_ms=duration_ms,
            error_code=str(error.get("code") or ""),
            origin=origin,
            recovery_action=recovery_action,
            retryable=retryable,
            autonomous_recovery_eligible=bool(
                retryable
                and recovery_action
                in {
                    "select_supported_version",
                    "refresh_discovery",
                    "repair_arguments",
                    "retry_same_idempotency",
                    "fallback_tool",
                }
            ),
            terminal_failure=terminal,
            human_takeover=(
                terminal and origin in {"policy", "schema"}
            ),
            transient_retry=(
                retryable
                and recovery_action == "retry_same_idempotency"
            ),
            details={"details": dict(error.get("details") or {})},
        )


__all__ = ["ProtocolGateway"]
