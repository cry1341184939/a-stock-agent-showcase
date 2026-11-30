from __future__ import annotations


TERMINAL_STATUSES = {"succeeded", "failed", "paused", "cancelled"}

AGENT_KINDS = {
    "main_agent": ("main", "主 Agent"),
    "wechat_channel_agent": ("wechat", "微信通道"),
    "general_agent": ("general", "General"),
    "knowledge_agent": ("knowledge", "LLM Wiki"),
    "research_agent": ("research", "研究/抖音"),
    "leader_strategy_agent": ("leader_strategy", "龙头策略"),
    "leader_verification_agent": (
        "leader_verification",
        "龙头验收",
    ),
    "etf_strategy_agent": ("etf_strategy", "ETF策略"),
    "etf_verification_agent": ("etf_verification", "ETF验收"),
    "stock_strategy_agent": ("stock_strategy", "个股策略"),
    "stock_verification_agent": (
        "stock_verification",
        "个股验收",
    ),
    "panel_agent": ("panel", "面板"),
    "operations_agent": ("operations", "Operations"),
    "repair_agent": ("repair", "维修"),
    "repair_verification_agent": (
        "repair_verification",
        "维修验收",
    ),
}

LIFECYCLE_LABELS = {
    "production": "生产",
    "read_only": "只读",
    "sandbox": "沙箱",
    "planned": "未实现",
    "offline": "离线",
    "quarantined": "隔离",
    "retired": "退役",
}

STRATEGY_REPLAY_ASSET = {
    "etf_strategy_agent": "etf",
    "etf_verification_agent": "etf",
    "stock_strategy_agent": "stock",
    "stock_verification_agent": "stock",
}


def _time_key(run):
    return str(run.get("updated_at") or run.get("created_at") or "")


def _latest_run(runs):
    if not runs:
        return None
    run = max(runs, key=_time_key)
    return {
        "run_id": str(run.get("run_id") or ""),
        "scenario_id": str(run.get("scenario_id") or ""),
        "status": str(run.get("status") or ""),
        "updated_at": str(run.get("updated_at") or ""),
        "goal": str(run.get("goal") or ""),
    }


def _counts(runs):
    counts = {
        "run_count": len(runs),
        "succeeded": 0,
        "failed": 0,
        "paused": 0,
        "running": 0,
        "waiting_confirmation": 0,
        "cancelled": 0,
    }
    for run in runs:
        status = str(run.get("status") or "")
        if status in counts:
            counts[status] += 1
        elif status == "running":
            counts["running"] += 1
    terminal = counts["succeeded"] + counts["failed"]
    counts["open_runs"] = (
        counts["paused"]
        + counts["running"]
        + counts["waiting_confirmation"]
    )
    counts["success_rate"] = (
        round(counts["succeeded"] / terminal * 100, 1)
        if terminal
        else None
    )
    return counts


def _check(key, label, ok, detail):
    return {
        "key": key,
        "label": label,
        "ok": ok,
        "detail": detail,
    }


def _promotion(card, runs, runtime_kind, replay_status):
    agent_id = card.agent_id
    lifecycle = card.lifecycle_status
    if agent_id.startswith("fake_"):
        return {
            "status": "internal",
            "label": "测试角色",
            "manual_confirmation_required": False,
            "checks": [],
            "note": "仅用于监工和权限测试，不计入业务角色",
        }
    if lifecycle == "production":
        return {
            "status": "production",
            "label": "生产运行",
            "manual_confirmation_required": False,
            "checks": [
                _check(
                    "runtime_wired",
                    "运行入口已接入",
                    bool(runtime_kind),
                    runtime_kind or "未接入",
                )
            ],
            "note": "已在生产通道运行",
        }
    if lifecycle == "read_only":
        return {
            "status": "read_only",
            "label": "只读运行",
            "manual_confirmation_required": False,
            "checks": [
                _check(
                    "runtime_wired",
                    "运行入口已接入",
                    bool(runtime_kind),
                    runtime_kind or "未接入",
                )
            ],
            "note": "只读角色，无写权限",
        }
    if lifecycle == "planned":
        return {
            "status": "blocked",
            "label": "未实现",
            "manual_confirmation_required": True,
            "checks": [],
            "note": "尚未实现",
        }
    counts = _counts(runs)
    checks = [
        _check(
            "runtime_wired",
            "运行入口已接入",
            bool(runtime_kind),
            runtime_kind or "未接入",
        ),
        _check(
            "has_successful_run",
            "至少一次成功运行",
            counts["succeeded"] > 0,
            "成功{}次".format(counts["succeeded"]),
        ),
        _check(
            "min_three_successful_runs",
            "至少三次成功运行",
            counts["succeeded"] >= 3,
            "成功{}次".format(counts["succeeded"]),
        ),
        _check(
            "success_rate_80",
            "近期成功率不低于80%",
            (
                counts["success_rate"] is not None
                and counts["success_rate"] >= 80
            ),
            "成功率{}".format(
                "{}%".format(counts["success_rate"])
                if counts["success_rate"] is not None
                else "暂无终态样本"
            ),
        ),
        _check(
            "no_paused_runs",
            "无暂停任务",
            counts["paused"] == 0,
            "暂停{}次".format(counts["paused"]),
        ),
        _check(
            "no_open_runs",
            "无运行中或待确认任务",
            counts["open_runs"] == 0,
            "未结束{}个".format(counts["open_runs"]),
        ),
    ]
    if agent_id in STRATEGY_REPLAY_ASSET:
        checks.append(_check(
            "latest_replay_match",
            "最近一次Replay一致",
            replay_status == "match",
            replay_status or "尚无Replay",
        ))
    if runtime_kind == "repair_control_plane":
        return {
            "status": "operating",
            "label": "外部控制面运行",
            "manual_confirmation_required": True,
            "checks": checks,
            "note": "巡检以8766维修库为准，不纳入Supervisor Run计数",
        }
    if not runtime_kind:
        status, label = "blocked", "运行入口缺失"
    elif counts["succeeded"] == 0:
        status, label = "not_started", "尚未验证"
    elif counts["succeeded"] < 3:
        status, label = "observing", "观察中"
    elif (
        counts["success_rate"] is not None
        and counts["success_rate"] < 80
    ):
        status, label = "attention", "需关注"
    elif counts["open_runs"] > 0:
        status, label = "attention", "存在未结束任务"
    elif (
        agent_id in STRATEGY_REPLAY_ASSET
        and replay_status != "match"
    ):
        status, label = "attention", "Replay待补"
    elif replay_status is not None and replay_status != "match":
        status, label = "attention", "Replay不一致"
    else:
        status, label = "ready_for_review", "可提交升级评审"
    return {
        "status": status,
        "label": label,
        "manual_confirmation_required": True,
        "checks": checks,
        "note": "升级仍需人工确认，系统不会自动提升",
    }


def build_agent_catalog(
    registry,
    runs,
    runtime_kinds=None,
    replay_statuses=None,
):
    runtime_kinds = runtime_kinds or {}
    replay_statuses = replay_statuses or {}
    runs = [run for run in (runs or []) if isinstance(run, dict)]
    by_agent = {}
    for run in runs:
        for agent_id in run.get("agent_ids") or []:
            by_agent.setdefault(str(agent_id), []).append(run)
    items = []
    for agent_id in registry.names():
        card = registry.get(agent_id)
        agent_runs = by_agent.get(agent_id, [])
        runtime_kind = str(runtime_kinds.get(agent_id) or "")
        asset = STRATEGY_REPLAY_ASSET.get(agent_id)
        replay_status = (
            replay_statuses.get(asset)
            if asset
            else None
        )
        kind, kind_label = AGENT_KINDS.get(
            agent_id,
            ("internal", "内部"),
        )
        if agent_id.startswith("fake_"):
            kind, kind_label = "internal", "测试"
        counts = _counts(agent_runs)
        items.append({
            "agent_id": agent_id,
            "name": card.name,
            "description": card.description,
            "kind": kind,
            "kind_label": kind_label,
            "internal": agent_id.startswith("fake_"),
            "lifecycle_status": card.lifecycle_status,
            "lifecycle_label": LIFECYCLE_LABELS.get(
                card.lifecycle_status,
                card.lifecycle_status,
            ),
            "risk_profile": card.risk_profile,
            "task_types": list(card.task_types),
            "allowed_tools": list(card.allowed_tools),
            "capabilities": [
                {
                    "capability": grant.capability,
                    "resource_scope": grant.resource_scope,
                }
                for grant in card.capabilities
            ],
            "runtime_kind": runtime_kind,
            "runtime_wired": bool(runtime_kind),
            "counts": counts,
            "last_run": _latest_run(agent_runs),
            "artifact_types": sorted({
                str(value)
                for run in agent_runs
                for value in (
                    (run.get("agent_artifacts") or {}).get(
                        agent_id
                    )
                    or []
                )
                if value
            }),
            "replay_status": replay_status,
            "promotion": _promotion(
                card,
                agent_runs,
                runtime_kind,
                replay_status,
            ),
        })
    items.sort(key=lambda item: (
        item["internal"],
        item["kind"],
        item["agent_id"],
    ))
    real = [item for item in items if not item["internal"]]
    lifecycle_counts = {}
    for item in real:
        key = item["lifecycle_status"]
        lifecycle_counts[key] = lifecycle_counts.get(key, 0) + 1
    return {
        "summary": {
            "total_agents": len(items),
            "real_agents": len(real),
            "internal_agents": len(items) - len(real),
            "production": lifecycle_counts.get("production", 0),
            "read_only": lifecycle_counts.get("read_only", 0),
            "sandbox": lifecycle_counts.get("sandbox", 0),
            "planned": lifecycle_counts.get("planned", 0),
            "runtime_wired": sum(
                1 for item in real if item["runtime_wired"]
            ),
            "with_successful_runs": sum(
                1
                for item in real
                if item["counts"]["succeeded"] > 0
            ),
            "ready_for_review": sum(
                1
                for item in real
                if item["promotion"]["status"] == "ready_for_review"
            ),
        },
        "items": items,
    }


__all__ = [
    "AGENT_KINDS",
    "LIFECYCLE_LABELS",
    "build_agent_catalog",
]
