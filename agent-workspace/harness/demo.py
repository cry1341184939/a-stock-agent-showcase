# -*- coding: utf-8 -*-
"""固定模拟单日场景，不访问真实行情、微信或交易接口。"""
from __future__ import annotations

import json
from pathlib import Path

from . import models
from . import policy as policy_module


DEMO_ROOT = Path(__file__).resolve().parent / "demo"


def load_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def load_scenario(scenario_id):
    path = DEMO_ROOT / "scenarios" / (str(scenario_id) + ".json")
    try:
        scenario = load_json(path)
    except Exception as exc:
        raise KeyError(scenario_id) from exc
    if scenario.get("scenario_id") != scenario_id:
        raise KeyError(scenario_id)
    return scenario


def execute_stage(stage, state, tools, policy):
    if stage == "account_snapshot":
        return tools.invoke("read_simulated_account", {})
    if stage == "premarket_analysis":
        news = load_json(DEMO_ROOT / "fixtures" / "news.json")
        return models.ToolResult(
            ok=True,
            output={
                "summary": news["summary"],
                "risk_points": news["risk_points"],
            },
        )
    if stage == "intraday_event_evidence":
        return tools.invoke("build_event_evidence", {})
    if stage == "policy_dry_run":
        decision = policy.evaluate({
            "action": "notify_user",
            "target": "wechat",
            "mode": "dry_run",
        })
        preview = tools.invoke(
            "preview_dry_run_message",
            {"decision": decision.decision},
        )
        return models.ToolResult(
            ok=True,
            output={
                "policy": decision.to_dict(),
                "message": preview.output,
            },
        )
    if stage == "close_review":
        return models.ToolResult(
            ok=True,
            output={
                "summary": "模拟单日已完成，所有消息仅 dry-run",
                "replay_ready": True,
            },
        )
    raise ValueError("unknown_stage")


def stage_label(stage):
    return {
        "account_snapshot": "读取模拟账户",
        "premarket_analysis": "生成盘前研判",
        "intraday_event_evidence": "整理盘中事件证据",
        "policy_dry_run": "执行 dry-run 门禁",
        "close_review": "生成收盘复盘",
    }.get(stage, stage)


__all__ = [
    "DEMO_ROOT",
    "load_json",
    "load_scenario",
    "execute_stage",
    "stage_label",
]
