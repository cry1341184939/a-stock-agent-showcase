from __future__ import annotations

import json

from .client import AStockAPIError, AStockReadOnlyClient
from .contracts import (
    DATE_PARAMETERS,
    EMPTY_PARAMETERS,
    DATE_RESOURCES,
    TOOL_SPECS,
)


def _tool_schema(spec):
    resource = str(spec["resource"])
    parameters = (
        DATE_PARAMETERS
        if resource in DATE_RESOURCES
        else EMPTY_PARAMETERS
    )
    return {
        "name": str(spec["name"]),
        "description": str(spec["description"]),
        "parameters": parameters,
    }


def _error_payload(code, detail=""):
    return {
        "ok": False,
        "error": str(code or "astock_plugin_error"),
        "detail": str(detail or ""),
    }


def _make_handler(spec, client):
    resource = str(spec["resource"])

    def handler(args=None, **kwargs):
        try:
            arguments = {} if args is None else dict(args)
            unknown = sorted(
                set(arguments) - {"trade_date"}
            )
            if unknown:
                raise AStockAPIError(
                    "unknown_arguments",
                    "不支持的参数: {}".format(", ".join(unknown)),
                )
            trade_date = arguments.get("trade_date", "")
            if trade_date not in (None, "") and not isinstance(trade_date, str):
                raise AStockAPIError(
                    "invalid_trade_date",
                    "交易日参数必须是 YYYY-MM-DD 字符串",
                )
            result = client.read(resource, trade_date=trade_date or "")
            return json.dumps(
                result,
                ensure_ascii=False,
                separators=(",", ":"),
            )
        except AStockAPIError as exc:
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
    read_client = client or AStockReadOnlyClient()
    for spec in TOOL_SPECS:
        name = str(spec["name"])
        ctx.register_tool(
            name=name,
            toolset="astock_readonly",
            schema=_tool_schema(spec),
            handler=_make_handler(spec, read_client),
            description=str(spec["description"]),
        )
