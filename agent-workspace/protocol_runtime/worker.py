from __future__ import annotations

import asyncio
import importlib.metadata
import json
import os
import sys
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from harness.contracts import stable_hash
from harness.supervisor.protocol_contracts import (
    map_a2a_state,
    protocol_error,
    protocol_error_from_mcp,
)
from harness.supervisor.protocol_schema import (
    schema_hash,
    validate_instance,
)


CLIENT_INFO_NAME = "astock_protocol_gateway"
CLIENT_INFO_VERSION = "1.0.0"


def _error(
    *,
    origin,
    protocol,
    code,
    message,
    retryable=False,
    recovery_action="stop",
    **kwargs,
):
    return {
        "ok": False,
        "error": protocol_error(
            origin=origin,
            protocol=protocol,
            code=code,
            message=message,
            retryable=retryable,
            recovery_action=recovery_action,
            **kwargs,
        ).to_dict(),
    }


def _version(package):
    try:
        return importlib.metadata.version(package)
    except importlib.metadata.PackageNotFoundError:
        return None


def _loopback(value):
    parsed = urlsplit(str(value or ""))
    if (
        parsed.scheme != "http"
        or str(parsed.hostname or "").lower()
        not in {"127.0.0.1", "localhost", "::1"}
    ):
        raise ValueError("loopback_required")
    return str(value).rstrip("/")


async def status(_payload=None):
    try:
        import mcp  # noqa: F401
        import a2a  # noqa: F401
        import jsonschema  # noqa: F401
        import pydantic  # noqa: F401
    except ImportError as exc:
        return _error(
            origin="transport",
            protocol="internal",
            code="protocol_sdk_missing",
            message="协议SDK未安装",
            details={"module": str(exc.name)},
        )
    versions = {
        "mcp": _version("mcp"),
        "a2a-sdk": _version("a2a-sdk"),
        "jsonschema": _version("jsonschema"),
        "pydantic": _version("pydantic"),
    }
    missing = [name for name, value in versions.items() if not value]
    if missing:
        return _error(
            origin="transport",
            protocol="internal",
            code="protocol_sdk_missing",
            message="协议SDK未安装",
            details={"missing": missing},
        )
    return {
        "ok": True,
        "protocol": "internal",
        "data": {
            "runtime": "isolated",
            "python": sys.version,
            "versions": versions,
            "transport": {
                "mcp": ["streamable_http", "stdio"],
                "a2a": ["JSONRPC"],
            },
        },
    }


def _mcp_target(server):
    from mcp import StdioServerParameters

    transport = str(server.get("transport") or "")
    if transport == "streamable_http":
        return _loopback(server.get("endpoint"))
    if transport == "stdio":
        env = os.environ.copy()
        workspace_root = str(Path(__file__).resolve().parents[1])
        current = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = (
            workspace_root
            if not current
            else workspace_root + os.pathsep + current
        )
        return StdioServerParameters(
            command=str(server.get("stdio_command") or ""),
            args=[str(item) for item in server.get("stdio_args") or []],
            cwd=str(server.get("stdio_cwd") or "") or None,
            env=env,
        )
    raise ValueError("invalid_mcp_transport")


def _mcp_tool_dict(tool):
    payload = tool.model_dump(mode="json")
    return {
        "name": str(payload.get("name") or ""),
        "description": str(payload.get("description") or ""),
        "input_schema": dict(
            payload.get("input_schema")
            or {
                "type": "object",
                "additionalProperties": True,
            }
        ),
        "output_schema": dict(
            payload.get("output_schema")
            or {
                "type": "object",
                "additionalProperties": True,
            }
        ),
        "annotations": dict(payload.get("annotations") or {}),
    }


async def _mcp_list_tools(client):
    tools = []
    cursor = None
    pages = 0
    while True:
        pages += 1
        if pages > 100:
            raise ValueError("mcp_tool_pagination_exceeded")
        result = await client.list_tools(cursor=cursor)
        tools.extend(_mcp_tool_dict(item) for item in result.tools)
        cursor = getattr(result, "next_cursor", None)
        if not cursor:
            break
    return tools


async def mcp_discover(payload):
    try:
        from mcp import Client, Implementation

        server = dict(payload.get("server") or {})
        target = _mcp_target(server)
        timeout = max(
            0.1,
            min(float(server.get("timeout_seconds") or 30), 600),
        )
        async with Client(
            target,
            mode="auto",
            read_timeout_seconds=timeout,
            client_info=Implementation(
                name=CLIENT_INFO_NAME,
                version=CLIENT_INFO_VERSION,
            ),
        ) as client:
            tools = await _mcp_list_tools(client)
            negotiated = str(client.protocol_version)
            server_info = getattr(client, "server_info", None)
            server_info_payload = (
                server_info.model_dump(mode="json")
                if server_info is not None
                else {}
            )
        return {
            "ok": True,
            "protocol": "mcp",
            "data": {
                "server_info": server_info_payload,
                "negotiated_version": negotiated,
                "tools": tools,
            },
        }
    except Exception as exc:
        return _mcp_exception(
            exc,
            server_id=str(
                (payload.get("server") or {}).get("server_id") or ""
            ),
            tool_name="",
        )


async def mcp_call(payload):
    tool_name = ""
    server_id = str(
        (payload.get("server") or {}).get("server_id") or ""
    )
    try:
        from mcp import Client, Implementation

        server = dict(payload.get("server") or {})
        target = _mcp_target(server)
        timeout = max(
            0.1,
            min(float(server.get("timeout_seconds") or 30), 600),
        )
        tool_name = str(payload.get("tool_name") or "")
        arguments = dict(payload.get("arguments") or {})
        expected_input_hash = str(
            payload.get("expected_input_schema_hash") or ""
        )
        expected_output_hash = str(
            payload.get("expected_output_schema_hash") or ""
        )
        async with Client(
            target,
            mode="auto",
            read_timeout_seconds=timeout,
            client_info=Implementation(
                name=CLIENT_INFO_NAME,
                version=CLIENT_INFO_VERSION,
            ),
        ) as client:
            tools = await _mcp_list_tools(client)
            current = next(
                (
                    item
                    for item in tools
                    if item.get("name") == tool_name
                ),
                None,
            )
            if current is None:
                raise ValueError("mcp_tool_not_found")
            input_schema = dict(current["input_schema"])
            output_schema = dict(current["output_schema"])
            if schema_hash(input_schema) != expected_input_hash:
                raise ValueError("schema_drift_blocked")
            if schema_hash(output_schema) != expected_output_hash:
                raise ValueError("schema_drift_blocked")
            validate_instance(input_schema, arguments, label="input")
            result = await client.call_tool(tool_name, arguments)
            structured = result.structured_content
            if (
                not result.is_error
                and structured is not None
                and output_schema
            ):
                validate_instance(
                    output_schema,
                    structured,
                    label="output",
                )
            return {
                "ok": True,
                "protocol": "mcp",
                "data": {
                    "is_error": bool(result.is_error),
                    "structured_content": structured,
                    "content": [
                        item.model_dump(mode="json")
                        for item in result.content
                    ],
                },
            }
    except Exception as exc:
        return _mcp_exception(
            exc,
            server_id=server_id,
            tool_name=tool_name,
        )


def _mcp_exception(exc, *, server_id, tool_name):
    try:
        from mcp import MCPError
    except ImportError:
        MCPError = ()
    if MCPError and isinstance(exc, MCPError):
        envelope = protocol_error_from_mcp(
            code=getattr(exc, "code", None),
            message=getattr(exc, "message", str(exc)),
            server_id=server_id,
            tool_name=tool_name,
        )
        return {"ok": False, "error": envelope.to_dict()}
    if isinstance(exc, ValueError):
        code = str(exc)
        origin = (
            "schema"
            if code.startswith(
                (
                    "schema_",
                    "input_schema_",
                    "output_schema_",
                )
            )
            else "protocol"
        )
        return _error(
            origin=origin,
            protocol="mcp",
            code=code,
            message="MCP协议或工具校验失败",
            server_id=server_id,
            tool_name=tool_name,
        )
    return _error(
        origin="transport",
        protocol="mcp",
        code="mcp_transport_error",
        message="MCP传输失败",
        retryable=True,
        recovery_action="retry_same_idempotency",
        server_id=server_id,
        tool_name=tool_name,
        details={"errorType": type(exc).__name__},
    )


async def _resolve_card(agent):
    import httpx
    from a2a.client import A2ACardResolver
    from google.protobuf.json_format import MessageToDict

    base_url = _loopback(agent.get("base_url"))
    timeout = max(
        0.1,
        min(float(agent.get("timeout_seconds") or 30), 600),
    )
    card_path = str(
        agent.get("agent_card_path")
        or "/.well-known/agent-card.json"
    )
    async with httpx.AsyncClient(timeout=timeout) as http_client:
        resolver = A2ACardResolver(http_client, base_url)
        card = await resolver.get_agent_card(
            relative_card_path=card_path
        )
    card_dict = MessageToDict(
        card,
        preserving_proto_field_name=False,
    )
    card_hash = stable_hash(card_dict)
    return base_url, timeout, card, card_dict, card_hash


def _card_summary(card, card_dict, card_hash):
    return {
        "name": card.name,
        "version": card.version,
        "description": card.description,
        "card_hash": card_hash,
        "security_schemes": list(card.security_schemes.keys()),
        "skills": [
            {
                "id": skill.id,
                "name": skill.name,
                "description": skill.description,
                "tags": list(skill.tags),
            }
            for skill in card.skills
        ],
        "interfaces": [
            {
                "url": item.url,
                "protocol_binding": item.protocol_binding,
                "protocol_version": item.protocol_version,
            }
            for item in card.supported_interfaces
        ],
        "raw": card_dict,
    }


async def a2a_discover(payload):
    try:
        agent = dict(payload.get("agent") or {})
        _, _, card, card_dict, card_hash = await _resolve_card(agent)
        expected = str(agent.get("expected_card_hash") or "")
        if expected and expected != card_hash:
            raise ValueError("agent_card_drift_blocked")
        return {
            "ok": True,
            "protocol": "a2a",
            "data": _card_summary(card, card_dict, card_hash),
        }
    except Exception as exc:
        return _a2a_exception(exc, agent.get("agent_id"))


async def _with_a2a_client(agent, callback):
    import httpx
    from a2a.client import ClientConfig, create_client

    _, timeout, card, _, card_hash = await _resolve_card(agent)
    expected = str(agent.get("expected_card_hash") or "")
    if expected and expected != card_hash:
        raise ValueError("agent_card_drift_blocked")
    async with httpx.AsyncClient(timeout=timeout) as http_client:
        config = ClientConfig(
            streaming=False,
            polling=False,
            httpx_client=http_client,
            supported_protocol_bindings=["JSONRPC"],
            use_client_preference=True,
        )
        client = await create_client(
            card,
            client_config=config,
        )
        try:
            result = await callback(client)
            return result, card_hash
        finally:
            await client.close()


def _message_from_payload(payload):
    from google.protobuf import json_format
    from google.protobuf.struct_pb2 import Struct
    from a2a.types import Message, Part, Role

    parts = []
    if str(payload.get("text") or ""):
        parts.append(Part(text=str(payload["text"])))
    if payload.get("data"):
        structured = Struct()
        json_format.ParseDict(dict(payload["data"]), structured)
        parts.append(
            Part(
                data=structured,
                media_type="application/json",
            )
        )
    if not parts:
        raise ValueError("message_content_required")
    return Message(
        role=Role.ROLE_USER,
        message_id=str(
            payload.get("message_id") or uuid.uuid4().hex
        ),
        context_id=str(payload.get("context_id") or ""),
        task_id=str(payload.get("task_id") or ""),
        parts=parts,
    )


def _message_text(message):
    if message is None:
        return ""
    texts = []
    for part in message.parts:
        kind = part.WhichOneof("content")
        if kind == "text":
            texts.append(part.text)
        elif kind == "data":
            from google.protobuf.json_format import MessageToDict

            texts.append(
                json.dumps(
                    MessageToDict(
                        part.data,
                        preserving_proto_field_name=True,
                    ),
                    ensure_ascii=False,
                )
            )
    return "\n".join(texts)


def _normalize_artifact(artifact):
    from google.protobuf.json_format import MessageToDict

    parts = []
    for part in artifact.parts:
        kind = part.WhichOneof("content")
        if kind == "text":
            if len(part.text.encode("utf-8")) > 200 * 1024:
                raise ValueError("artifact_text_too_large")
            parts.append({"type": "text", "text": part.text})
        elif kind == "data":
            data = MessageToDict(
                part.data,
                preserving_proto_field_name=True,
            )
            if len(
                json.dumps(
                    data,
                    ensure_ascii=False,
                ).encode("utf-8")
            ) > 200 * 1024:
                raise ValueError("artifact_data_too_large")
            parts.append({
                "type": "data",
                "data": data,
            })
        elif kind == "url":
            if len(part.url) > 2048:
                raise ValueError("artifact_url_too_long")
            parts.append({"type": "url", "url": part.url})
        elif kind == "raw":
            if len(part.raw) > 4 * 1024 * 1024:
                raise ValueError("artifact_raw_too_large")
            parts.append({
                "type": "raw",
                "bytes": len(part.raw),
                "sha256": stable_hash(part.raw.hex()),
            })
        else:
            raise ValueError("artifact_part_invalid")
    payload = {
        "artifact_id": artifact.artifact_id,
        "name": artifact.name,
        "description": artifact.description,
        "parts": parts,
        "metadata": MessageToDict(
            artifact.metadata,
            preserving_proto_field_name=True,
        )
        if artifact.HasField("metadata")
        else {},
    }
    payload["content_hash"] = stable_hash(payload)
    payload["trust_level"] = "external_unverified"
    return payload


def _normalize_task(task):
    from a2a.types import TaskState

    state = TaskState.Name(task.status.state)
    return {
        "task_id": task.id,
        "context_id": task.context_id,
        "state": state,
        "internal_status": map_a2a_state(state),
        "message": (
            _message_text(task.status.message)
            if task.status.HasField("message")
            else ""
        ),
        "artifacts": [
            _normalize_artifact(artifact)
            for artifact in task.artifacts
        ],
        "history": [
            _message_text(item)[:20000]
            for item in list(task.history)[-20:]
        ],
    }


def _direct_message(message, context_id=""):
    return {
        "task_id": "",
        "context_id": message.context_id or context_id,
        "state": "TASK_STATE_COMPLETED",
        "internal_status": "succeeded",
        "message": _message_text(message),
        "artifacts": [],
        "history": [_message_text(message)],
    }


async def a2a_send(payload):
    agent = dict(payload.get("agent") or {})
    try:
        from a2a.types import SendMessageRequest

        request = SendMessageRequest(
            message=_message_from_payload(payload)
        )

        async def callback(client):
            first = None
            async for event in client.send_message(request):
                first = event
                break
            if first is None:
                raise ValueError("a2a_empty_response")
            if first.HasField("task"):
                return _normalize_task(first.task)
            if first.HasField("message"):
                return _direct_message(
                    first.message,
                    payload.get("context_id") or "",
                )
            if first.HasField("status_update"):
                from a2a.types import TaskState

                state_name = TaskState.Name(
                    first.status_update.status.state
                )
                return {
                    "task_id": first.status_update.task_id,
                    "context_id": first.status_update.context_id,
                    "state": state_name,
                    "internal_status": map_a2a_state(state_name),
                    "message": _message_text(
                        first.status_update.status.message
                    )
                    if first.status_update.status.HasField("message")
                    else "",
                    "artifacts": [],
                    "history": [],
                }
            raise ValueError("a2a_unexpected_response")

        task, card_hash = await _with_a2a_client(
            agent,
            callback,
        )
        return {
            "ok": True,
            "protocol": "a2a",
            "data": {
                "card_hash": card_hash,
                "task": task,
            },
        }
    except Exception as exc:
        return _a2a_exception(exc, agent.get("agent_id"))


async def a2a_get(payload):
    agent = dict(payload.get("agent") or {})
    task_id = str(payload.get("task_id") or "")
    if not task_id:
        return _error(
            origin="protocol",
            protocol="a2a",
            code="task_id_required",
            message="A2A任务ID不能为空",
            task_id=task_id,
        )
    try:
        from a2a.types import GetTaskRequest

        async def callback(client):
            return _normalize_task(
                await client.get_task(
                    GetTaskRequest(id=task_id)
                )
            )

        task, card_hash = await _with_a2a_client(
            agent,
            callback,
        )
        return {
            "ok": True,
            "protocol": "a2a",
            "data": {
                "card_hash": card_hash,
                "task": task,
            },
        }
    except Exception as exc:
        return _a2a_exception(exc, agent.get("agent_id"))


async def a2a_cancel(payload):
    agent = dict(payload.get("agent") or {})
    task_id = str(payload.get("task_id") or "")
    if not task_id:
        return _error(
            origin="protocol",
            protocol="a2a",
            code="task_id_required",
            message="A2A任务ID不能为空",
            task_id=task_id,
        )
    try:
        from a2a.types import CancelTaskRequest

        async def callback(client):
            return _normalize_task(
                await client.cancel_task(
                    CancelTaskRequest(id=task_id)
                )
            )

        task, card_hash = await _with_a2a_client(
            agent,
            callback,
        )
        return {
            "ok": True,
            "protocol": "a2a",
            "data": {
                "card_hash": card_hash,
                "task": task,
            },
        }
    except Exception as exc:
        return _a2a_exception(exc, agent.get("agent_id"))


def _a2a_exception(exc, agent_id):
    try:
        from a2a.client.errors import (
            A2AClientError,
            AgentCardResolutionError,
        )
    except ImportError:
        A2AClientError = AgentCardResolutionError = ()
    if isinstance(exc, ValueError):
        origin = (
            "protocol"
            if str(exc).startswith("agent_card")
            or str(exc) in {
                "a2a_empty_response",
                "a2a_unexpected_response",
                "message_content_required",
                "task_id_required",
            }
            else "schema"
        )
        return _error(
            origin=origin,
            protocol="a2a",
            code=str(exc),
            message="A2A协议或数据校验失败",
            server_id=str(agent_id or ""),
        )
    if AgentCardResolutionError and isinstance(
        exc,
        AgentCardResolutionError,
    ):
        return _error(
            origin="protocol",
            protocol="a2a",
            code="agent_card_resolution_failed",
            message="A2A Agent Card 获取失败",
            retryable=True,
            recovery_action="refresh_discovery",
            server_id=str(agent_id or ""),
            details={"status_code": getattr(exc, "status_code", None)},
        )
    if A2AClientError and isinstance(exc, A2AClientError):
        return _error(
            origin="transport",
            protocol="a2a",
            code="a2a_client_error",
            message="A2A客户端通信失败",
            retryable=True,
            recovery_action="retry_same_idempotency",
            server_id=str(agent_id or ""),
            details={"errorType": type(exc).__name__},
        )
    return _error(
        origin="transport",
        protocol="a2a",
        code="a2a_transport_error",
        message="A2A传输失败",
        retryable=True,
        recovery_action="retry_same_idempotency",
        server_id=str(agent_id or ""),
        details={"errorType": type(exc).__name__},
    )


async def dispatch(payload):
    command = str((payload or {}).get("command") or "")
    handlers = {
        "status": status,
        "mcp.discover": mcp_discover,
        "mcp.call": mcp_call,
        "a2a.discover": a2a_discover,
        "a2a.send": a2a_send,
        "a2a.get": a2a_get,
        "a2a.cancel": a2a_cancel,
    }
    handler = handlers.get(command)
    if handler is None:
        return _error(
            origin="protocol",
            protocol="internal",
            code="worker_command_forbidden",
            message="协议Worker命令未登记",
        )
    return await handler(payload or {})


def main():
    try:
        raw = sys.stdin.buffer.read().decode("utf-8")
        payload = json.loads(raw)
        result = asyncio.run(dispatch(payload))
    except Exception as exc:
        result = _error(
            origin="protocol",
            protocol="internal",
            code="protocol_worker_crash",
            message="协议Worker异常退出",
            details={"errorType": type(exc).__name__},
        )
    sys.stdout.write(
        json.dumps(result, ensure_ascii=False, default=str)
    )
    sys.stdout.flush()


if __name__ == "__main__":
    main()
