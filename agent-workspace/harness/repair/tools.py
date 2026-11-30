from __future__ import annotations

import time
import uuid
from dataclasses import dataclass


@dataclass(frozen=True)
class RepairTool:
    tool_name: str
    handler: object
    read_only: bool = True
    capability: str = "repair.read"


class RepairToolRegistry:
    def __init__(self, allowed_tools=None):
        self.allowed_tools = set(allowed_tools or ())
        self._tools = {}

    def register(self, tool):
        if tool.tool_name in self._tools:
            raise ValueError("duplicate_repair_tool")
        self._tools[tool.tool_name] = tool
        self.allowed_tools.add(tool.tool_name)
        return tool

    def invoke(self, tool_call):
        payload = dict(tool_call or {})
        tool_name = str(payload.get("tool_name") or "")
        started = time.perf_counter()
        trace_id = "trace_" + uuid.uuid4().hex
        if tool_name not in self.allowed_tools:
            return {
                "trace_id": trace_id,
                "tool_name": tool_name,
                "ok": False,
                "status": "denied",
                "error": "tool_not_allowed",
                "duration_ms": 0,
                "output": {},
            }
        tool = self._tools.get(tool_name)
        if tool is None:
            return {
                "trace_id": trace_id,
                "tool_name": tool_name,
                "ok": False,
                "status": "denied",
                "error": "tool_not_registered",
                "duration_ms": 0,
                "output": {},
            }
        try:
            output = tool.handler(dict(payload.get("arguments") or {}))
            return {
                "trace_id": trace_id,
                "tool_name": tool_name,
                "ok": True,
                "status": "succeeded",
                "error": "",
                "duration_ms": round(
                    (time.perf_counter() - started) * 1000,
                    2,
                ),
                "output": dict(output or {}),
            }
        except Exception as exc:
            return {
                "trace_id": trace_id,
                "tool_name": tool_name,
                "ok": False,
                "status": "failed",
                "error": type(exc).__name__,
                "duration_ms": round(
                    (time.perf_counter() - started) * 1000,
                    2,
                ),
                "output": {"message": str(exc)[:300]},
            }


def build_default_tools(sandbox, providers=None):
    providers = dict(providers or {})
    registry = RepairToolRegistry()
    for tool_name, key in (
        ("repair.process.inspect", "process"),
        ("repair.port.inspect", "port"),
        ("repair.api.read", "api"),
        ("repair.log.read", "log"),
        ("repair.db.read", "db"),
        ("repair.config.read", "config"),
        ("repair.scheduler.read", "scheduler"),
        ("repair.wechat.read", "wechat"),
    ):
        provider = providers.get(key)
        if provider is None:
            continue
        registry.register(
            RepairTool(
                tool_name=tool_name,
                handler=provider,
                read_only=True,
                capability="repair.read",
            )
        )
    registry.register(
        RepairTool(
            tool_name="repair.sandbox.run",
            handler=sandbox.run,
            read_only=False,
            capability="repair.sandbox.write",
        )
    )
    return registry


__all__ = [
    "RepairTool",
    "RepairToolRegistry",
    "build_default_tools",
]
