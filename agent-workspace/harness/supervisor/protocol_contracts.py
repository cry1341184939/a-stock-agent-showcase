from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from harness.contracts import stable_hash


SAFE_RESOURCE_RE = re.compile(r"^[a-z][a-z0-9_-]{1,63}$")
SAFE_TOOL_RE = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")
MCP_TRANSPORTS = {"streamable_http", "stdio"}
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
A2A_INTERNAL_STATES = {
    "submitted",
    "working",
    "completed",
    "failed",
    "canceled",
    "input_required",
    "rejected",
    "auth_required",
}
PROTOCOL_ERROR_ORIGINS = {
    "protocol",
    "transport",
    "tool",
    "schema",
    "policy",
    "agent",
}


def _safe_resource_id(value):
    value = str(value or "").strip()
    if not SAFE_RESOURCE_RE.fullmatch(value):
        raise ValueError("invalid_resource_id")
    return value


def _safe_tool_name(value):
    value = str(value or "").strip()
    if not SAFE_TOOL_RE.fullmatch(value):
        raise ValueError("invalid_tool_name")
    return value


def normalize_loopback_url(value):
    raw = str(value or "").strip()
    parsed = urlsplit(raw)
    if parsed.scheme != "http":
        raise ValueError("loopback_required")
    if parsed.username or parsed.password:
        raise ValueError("url_credentials_forbidden")
    if str(parsed.hostname or "").lower() not in LOOPBACK_HOSTS:
        raise ValueError("loopback_required")
    if parsed.query or parsed.fragment:
        raise ValueError("url_query_or_fragment_forbidden")
    host = str(parsed.hostname or "").lower()
    port = parsed.port
    netloc = host if port is None else f"{host}:{port}"
    path = parsed.path or ""
    return f"http://{netloc}{path}"


@dataclass(frozen=True)
class McpServerSpec:
    server_id: str
    transport: str
    endpoint: str = ""
    trusted_tools: tuple = ()
    timeout_seconds: float = 30.0
    stdio_command: str = ""
    stdio_args: tuple = ()
    stdio_cwd: str = ""
    description: str = ""

    def __post_init__(self):
        object.__setattr__(
            self,
            "server_id",
            _safe_resource_id(self.server_id),
        )
        transport = str(self.transport or "").strip().lower()
        if transport not in MCP_TRANSPORTS:
            raise ValueError("invalid_mcp_transport")
        object.__setattr__(self, "transport", transport)
        tools = tuple(
            dict.fromkeys(
                _safe_tool_name(item)
                for item in (self.trusted_tools or ())
            )
        )
        if not tools:
            raise ValueError("trusted_tools_required")
        object.__setattr__(self, "trusted_tools", tools)
        timeout = float(self.timeout_seconds)
        if not 0.1 <= timeout <= 600:
            raise ValueError("invalid_protocol_timeout")
        object.__setattr__(self, "timeout_seconds", timeout)
        if transport == "streamable_http":
            if not str(self.endpoint or "").strip():
                raise ValueError("mcp_endpoint_required")
            object.__setattr__(
                self,
                "endpoint",
                normalize_loopback_url(self.endpoint),
            )
        else:
            if self.endpoint:
                raise ValueError("stdio_endpoint_forbidden")
            command = Path(str(self.stdio_command or "").strip())
            if not command.is_absolute():
                raise ValueError("stdio_command_must_be_absolute")
            object.__setattr__(self, "stdio_command", str(command))
            args = tuple(str(item) for item in (self.stdio_args or ()))
            object.__setattr__(self, "stdio_args", args)
            cwd = str(self.stdio_cwd or "").strip()
            if cwd and not Path(cwd).is_absolute():
                raise ValueError("stdio_cwd_must_be_absolute")
            object.__setattr__(self, "stdio_cwd", cwd)

    def worker_payload(self):
        return {
            "server_id": self.server_id,
            "transport": self.transport,
            "endpoint": self.endpoint,
            "trusted_tools": list(self.trusted_tools),
            "timeout_seconds": self.timeout_seconds,
            "stdio_command": self.stdio_command,
            "stdio_args": list(self.stdio_args),
            "stdio_cwd": self.stdio_cwd,
            "description": self.description,
        }


@dataclass(frozen=True)
class A2aAgentSpec:
    agent_id: str
    base_url: str
    allowed_task_types: tuple = ()
    expected_card_hash: str = ""
    timeout_seconds: float = 30.0
    agent_card_path: str = "/.well-known/agent-card.json"

    def __post_init__(self):
        object.__setattr__(
            self,
            "agent_id",
            _safe_resource_id(self.agent_id),
        )
        object.__setattr__(
            self,
            "base_url",
            normalize_loopback_url(self.base_url).rstrip("/"),
        )
        tasks = tuple(
            dict.fromkeys(
                _safe_tool_name(item)
                for item in (self.allowed_task_types or ())
            )
        )
        if not tasks:
            raise ValueError("allowed_task_types_required")
        object.__setattr__(self, "allowed_task_types", tasks)
        timeout = float(self.timeout_seconds)
        if not 0.1 <= timeout <= 600:
            raise ValueError("invalid_protocol_timeout")
        object.__setattr__(self, "timeout_seconds", timeout)
        path = str(self.agent_card_path or "").strip()
        if not path.startswith("/") or ".." in Path(path).parts:
            raise ValueError("invalid_agent_card_path")
        object.__setattr__(self, "agent_card_path", path)

    def worker_payload(self):
        return {
            "agent_id": self.agent_id,
            "base_url": self.base_url,
            "allowed_task_types": list(self.allowed_task_types),
            "expected_card_hash": self.expected_card_hash,
            "timeout_seconds": self.timeout_seconds,
            "agent_card_path": self.agent_card_path,
        }


@dataclass(frozen=True)
class McpToolDescriptor:
    server_id: str
    remote_name: str
    description: str
    input_schema: dict
    output_schema: dict
    input_schema_hash: str
    output_schema_hash: str
    annotations: dict = field(default_factory=dict)
    read_only: bool = True

    def __post_init__(self):
        object.__setattr__(
            self,
            "server_id",
            _safe_resource_id(self.server_id),
        )
        object.__setattr__(
            self,
            "remote_name",
            _safe_tool_name(self.remote_name),
        )
        if len(self.qualified_name) > 80:
            raise ValueError("qualified_tool_name_too_long")
        if not self.input_schema_hash or not self.output_schema_hash:
            raise ValueError("schema_hash_required")

    @property
    def qualified_name(self):
        return f"{self.server_id}__{self.remote_name}"

    def to_dict(self):
        return {
            "server_id": self.server_id,
            "remote_name": self.remote_name,
            "tool_name": self.qualified_name,
            "description": self.description,
            "input_schema": dict(self.input_schema),
            "output_schema": dict(self.output_schema),
            "input_schema_hash": self.input_schema_hash,
            "output_schema_hash": self.output_schema_hash,
            "annotations": dict(self.annotations),
            "read_only": bool(self.read_only),
        }


@dataclass(frozen=True)
class ProtocolErrorEnvelope:
    origin: str
    protocol: str
    code: str
    message: str
    retryable: bool = False
    recovery_action: str = "stop"
    wire_code: int | None = None
    server_id: str = ""
    tool_name: str = ""
    task_id: str = ""
    request_id: str = ""
    trace_id: str = ""
    retry_after_ms: int | None = None
    details: dict = field(default_factory=dict)
    error_id: str = ""

    def __post_init__(self):
        if self.origin not in PROTOCOL_ERROR_ORIGINS:
            raise ValueError("invalid_protocol_error_origin")
        if self.protocol not in {"mcp", "a2a", "internal"}:
            raise ValueError("invalid_protocol")
        if not str(self.code or "").strip():
            raise ValueError("protocol_error_code_required")
        if not self.error_id:
            object.__setattr__(
                self,
                "error_id",
                "err_" + uuid.uuid4().hex,
            )

    def to_dict(self):
        return {
            "error_id": self.error_id,
            "origin": self.origin,
            "protocol": self.protocol,
            "code": self.code,
            "wire_code": self.wire_code,
            "message": str(self.message or "")[:500],
            "retryable": bool(self.retryable),
            "recovery_action": self.recovery_action,
            "server_id": self.server_id,
            "tool_name": self.tool_name,
            "task_id": self.task_id,
            "request_id": self.request_id,
            "trace_id": self.trace_id,
            "retry_after_ms": self.retry_after_ms,
            "details": dict(self.details or {}),
        }


class ProtocolRuntimeUnavailable(RuntimeError):
    pass


def map_a2a_state(value):
    normalized = str(value or "").strip().upper()
    if normalized.startswith("TASK_STATE_"):
        normalized = normalized[len("TASK_STATE_"):]
    normalized = normalized.lower()
    return {
        "submitted": "running",
        "working": "running",
        "completed": "succeeded",
        "failed": "failed",
        "canceled": "cancelled",
        "cancelled": "cancelled",
        "input_required": "paused",
        "auth_required": "paused",
        "rejected": "denied",
    }.get(normalized, "reconcile_required")


def protocol_error_from_mcp(
    *,
    code,
    message,
    protocol="mcp",
    server_id="",
    tool_name="",
):
    mapping = {
        -32020: (
            "header_body_mismatch",
            False,
            "stop",
        ),
        -32021: (
            "missing_client_capability",
            False,
            "stop",
        ),
        -32022: (
            "unsupported_protocol_version",
            True,
            "select_supported_version",
        ),
    }
    error_code, retryable, recovery = mapping.get(
        int(code) if isinstance(code, int) else -1,
        ("mcp_protocol_error", False, "stop"),
    )
    return ProtocolErrorEnvelope(
        origin="protocol",
        protocol=protocol,
        code=error_code,
        wire_code=int(code) if isinstance(code, int) else None,
        message=str(message or ""),
        retryable=retryable,
        recovery_action=recovery,
        server_id=str(server_id or ""),
        tool_name=str(tool_name or ""),
    )


def protocol_error(
    *,
    origin,
    protocol,
    code,
    message,
    retryable=False,
    recovery_action="stop",
    **details,
):
    known = {
        "server_id",
        "tool_name",
        "task_id",
        "request_id",
        "trace_id",
        "wire_code",
        "retry_after_ms",
    }
    extra = {
        key: details.pop(key)
        for key in list(details)
        if key in known
    }
    return ProtocolErrorEnvelope(
        origin=origin,
        protocol=protocol,
        code=code,
        message=message,
        retryable=bool(retryable),
        recovery_action=recovery_action,
        details=details,
        **extra,
    )


def discovery_fingerprint(payload):
    return stable_hash(payload)


__all__ = [
    "A2A_INTERNAL_STATES",
    "A2aAgentSpec",
    "LOOPBACK_HOSTS",
    "MCP_TRANSPORTS",
    "McpServerSpec",
    "McpToolDescriptor",
    "PROTOCOL_ERROR_ORIGINS",
    "ProtocolErrorEnvelope",
    "ProtocolRuntimeUnavailable",
    "discovery_fingerprint",
    "map_a2a_state",
    "normalize_loopback_url",
    "protocol_error",
    "protocol_error_from_mcp",
]
