# -*- coding: utf-8 -*-
"""只读取仓库内 fixture 的离线演示工具。"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from . import models


DEMO_ROOT = Path(__file__).resolve().parent / "demo"
ALLOWED_FIXTURES = {"account.json", "market.json", "news.json"}


@dataclass(frozen=True)
class RegisteredTool:
    spec: models.ToolSpec
    handler: object


class ToolRegistry:
    def __init__(self, fixture_root=None):
        self.fixture_root = Path(
            fixture_root or DEMO_ROOT / "fixtures"
        ).resolve()
        self._tools = {
            "read_simulated_account": RegisteredTool(
                models.ToolSpec(
                    name="read_simulated_account",
                    description="读取模拟账户",
                    permission="read_only",
                ),
                self._read_account,
            ),
            "read_simulated_market": RegisteredTool(
                models.ToolSpec(
                    name="read_simulated_market",
                    description="读取模拟行情",
                    permission="read_only",
                ),
                self._read_market,
            ),
            "build_event_evidence": RegisteredTool(
                models.ToolSpec(
                    name="build_event_evidence",
                    description="整理模拟事件证据",
                    permission="read_only",
                ),
                self._build_evidence,
            ),
            "preview_dry_run_message": RegisteredTool(
                models.ToolSpec(
                    name="preview_dry_run_message",
                    description="生成 dry-run 通知预览",
                    permission="dry_run",
                ),
                self._preview_message,
            ),
        }

    def names(self):
        return sorted(self._tools)

    def get(self, name):
        if name not in self._tools:
            raise KeyError(name)
        return self._tools[name].spec

    def invoke(self, name, input_value):
        item = self._tools.get(name)
        if item is None:
            return models.ToolResult(
                ok=False,
                error_code="not_found",
                error_message="工具不存在",
            )
        try:
            output = item.handler(dict(input_value or {}))
            if isinstance(output, models.ToolResult):
                return output
            return models.ToolResult(ok=True, output=output)
        except FileNotFoundError:
            return models.ToolResult(
                ok=False,
                error_code="not_found",
                error_message="演示 fixture 不存在",
            )
        except Exception:
            return models.ToolResult(
                ok=False,
                error_code="unavailable",
                error_message="演示工具不可用",
            )

    def _load_fixture(self, name):
        if name not in ALLOWED_FIXTURES:
            raise ValueError("fixture_not_allowed")
        path = self.fixture_root / name
        return json.loads(path.read_text(encoding="utf-8"))

    def _read_account(self, _input):
        return self._load_fixture("account.json")

    def _read_market(self, _input):
        return self._load_fixture("market.json")

    def _build_evidence(self, _input):
        market = self._load_fixture("market.json")
        news = self._load_fixture("news.json")
        return {
            "code": market["code"],
            "name": market["name"],
            "event": market["event"],
            "price": market["last_price"],
            "news_summary": news["summary"],
            "risk_points": news["risk_points"],
            "source": "simulated_fixture",
        }

    def _preview_message(self, input_value):
        decision = str(input_value.get("decision") or "dry_run_only")
        return {
            "delivery": "dry_run",
            "decision": decision,
            "message": "【模拟通知】本消息只演示生成过程，不会发送微信。",
        }


__all__ = ["ToolRegistry", "RegisteredTool", "DEMO_ROOT"]
