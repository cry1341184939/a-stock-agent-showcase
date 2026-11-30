from __future__ import annotations

import json

from .client import CodingBridgeClient, CodingBridgeError
from .contracts import ALLOWED_ARGUMENTS, TOOL_SPECS


def _error_payload(code, detail=""):
    return {
        "ok": False,
        "error": str(code or "coding_plugin_error"),
        "detail": str(detail or ""),
    }


def _make_handler(tool_name, client):
    allowed = ALLOWED_ARGUMENTS[str(tool_name)]

    def handler(args=None, **kwargs):
        try:
            arguments = {} if args is None else dict(args)
            unknown = sorted(set(arguments) - allowed)
            if unknown:
                raise CodingBridgeError(
                    "coding_arguments_invalid",
                    ", ".join(unknown),
                )
            result = client.execute(tool_name, arguments)
            return json.dumps(
                result,
                ensure_ascii=False,
                separators=(",", ":"),
            )
        except CodingBridgeError as exc:
            payload = _error_payload(exc.code, exc.detail)
        except Exception as exc:
            payload = _error_payload(
                type(exc).__name__,
                str(exc)[:180],
            )
        return json.dumps(
            payload,
            ensure_ascii=False,
            separators=(",", ":"),
        )

    return handler


def register(ctx, client=None):
    bridge_client = client or CodingBridgeClient()
    for spec in TOOL_SPECS:
        name = str(spec["name"])
        ctx.register_tool(
            name=name,
            toolset="astock_coding",
            schema={
                "name": name,
                "description": str(spec["description"]),
                "parameters": spec["parameters"],
            },
            handler=_make_handler(name, bridge_client),
            description=str(spec["description"]),
        )


__all__ = ["register"]
