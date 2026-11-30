from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from harness.contracts import stable_hash


def _timestamp():
    return datetime.now().astimezone().isoformat(timespec="seconds")


class LeaderSandboxStore:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.candidates = self.root / "candidates"
        self.verifications = self.root / "verifications"
        self.candidates.mkdir(parents=True, exist_ok=True)
        self.verifications.mkdir(parents=True, exist_ok=True)

    def _write(self, directory, run_id, payload):
        safe_id = str(run_id or "run_unknown").replace("/", "_")
        path = directory / (safe_id + ".json")
        temp = path.with_suffix(".json.tmp")
        temp.write_text(
            json.dumps(
                payload,
                ensure_ascii=False,
                sort_keys=True,
            ),
            encoding="utf-8",
        )
        os.replace(temp, path)
        return path

    def save_candidate(self, run_id, payload):
        return self._write(self.candidates, run_id, payload)

    def save_verification(self, run_id, payload):
        return self._write(self.verifications, run_id, payload)


def _stock_context(research_context, code):
    stocks = (research_context or {}).get("stocks") or {}
    item = stocks.get(code) if isinstance(stocks, dict) else None
    return item if isinstance(item, dict) else {}


def _history_summary(history):
    history = history if isinstance(history, dict) else {}
    return {
        "prediction_count": int(history.get("prediction_count") or 0),
        "settled_count": int(history.get("settled_count") or 0),
        "primary_hit_rate": history.get("primary_hit_rate"),
        "open_hit_rate": history.get("open_hit_rate"),
        "path_hit_rate": history.get("path_hit_rate"),
        "close_hit_rate": history.get("close_hit_rate"),
        "avg_open_to_close_pct": history.get(
            "avg_open_to_close_pct"
        ),
        "worst_max_adverse_pct": history.get(
            "worst_max_adverse_pct"
        ),
        "latest_target_date": history.get("latest_target_date"),
        "retrospective_settled_count": int(
            history.get("retrospective_settled_count") or 0
        ),
        "retrospective_prediction_count": int(
            history.get("retrospective_prediction_count") or 0
        ),
    }


def _as_float(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _stale_ladder(research_context):
    ladder = (research_context or {}).get("ladder") or {}
    freshness = ladder.get("freshness_days")
    try:
        return int(freshness) > 0
    except (TypeError, ValueError):
        trade_date = str(ladder.get("trade_date") or "")[:10]
        cutoff = str(
            (research_context or {}).get("knowledge_cutoff") or ""
        )[:10]
        return bool(trade_date and cutoff and cutoff > trade_date)


def _priority_score(mention_count, tags, history):
    score = float(mention_count)
    board_levels = [
        int(tag.split("_")[-1])
        for tag in tags
        if tag.startswith("ladder_")
        and tag.split("_")[-1].isdigit()
    ]
    if board_levels:
        score += max(0, max(board_levels) - 1) * 2
    if "branch_leader" in tags:
        score += 3
    if "capacity_anchor" in tags:
        score += 2
    if "branch_representative" in tags:
        score += 1
    if "negative_follower" in tags:
        score -= 3
    settled_count = max(
        0,
        int(history.get("settled_count") or 0)
        - int(history.get("retrospective_settled_count") or 0),
    )
    score += min(settled_count, 5) * 0.2
    primary_hit_rate = _as_float(history.get("primary_hit_rate"))
    if settled_count >= 10 and primary_hit_rate is not None:
        score += primary_hit_rate * 2
    return round(score, 4)


def _priority(score):
    if score >= 7:
        return "high"
    if score >= 3:
        return "medium"
    return "low"


def _batch_codes(batch):
    codes = set()
    for stock in (batch or {}).get("focus_stocks") or []:
        if (
            isinstance(stock, dict)
            and stock.get("mapping_status") == "unique"
            and str(stock.get("code") or "").strip()
        ):
            codes.add(str(stock["code"]).strip())
    if codes:
        return tuple(sorted(codes))
    for video in (batch or {}).get("videos") or []:
        for stock in video.get("focus_stocks") or []:
            if (
                isinstance(stock, dict)
                and stock.get("mapping_status") == "unique"
                and str(stock.get("code") or "").strip()
            ):
                codes.add(str(stock["code"]).strip())
    return tuple(sorted(codes))


def _knowledge_cutoff(batch, inputs):
    explicit = str((inputs or {}).get("knowledge_cutoff") or "").strip()
    if explicit:
        return explicit
    china_tz = timezone(timedelta(hours=8))
    candidates = []
    for video in (batch or {}).get("videos") or []:
        raw = str(video.get("published_at") or "").strip()
        if not raw:
            continue
        try:
            parsed = datetime.fromisoformat(
                raw.replace("Z", "+00:00")
            )
        except ValueError:
            continue
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=china_tz)
        candidates.append((parsed, raw))
    if not candidates:
        return ""
    candidates.sort(key=lambda item: item[0])
    return candidates[-1][1]


def _normalized_cutoff(value):
    china_tz = timezone(timedelta(hours=8))
    try:
        parsed = datetime.fromisoformat(
            str(value or "").strip().replace("Z", "+00:00")
        )
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=china_tz)
    return parsed.astimezone(china_tz)


def build_leader_candidate(
    batch,
    snapshot_id,
    evidence_artifact_id,
    research_context=None,
):
    research_context = (
        research_context
        if isinstance(research_context, dict)
        else {}
    )
    stocks = {}
    conflicts = []
    focus_stocks = list(batch.get("focus_stocks") or [])
    if focus_stocks:
        prepared_focus_stocks = []
        for stock in focus_stocks:
            item = dict(stock)
            if item.get("video_ids"):
                item["mention_count"] = len({
                    str(video_id) for video_id in item["video_ids"]
                    if video_id
                })
            prepared_focus_stocks.append(item)
        for stock in prepared_focus_stocks:
            if stock.get("mapping_status") != "unique":
                conflicts.append({
                    "code": str(stock.get("code") or ""),
                    "name": str(
                        stock.get("name")
                        or stock.get("raw_name")
                        or ""
                    ),
                    "mapping_status": str(
                        stock.get("mapping_status") or "unknown"
                    ),
                    "mention_count": int(
                        stock.get("mention_count") or 1
                    ),
                    "reason": "ambiguous_mapping",
                })
                continue
            code = str(stock.get("code") or "")
            if not code:
                continue
            item = stocks.setdefault(code, {
                "code": code,
                "name": str(stock.get("name") or code),
                "mention_count": 0,
                "authors": set(),
                "video_ids": set(),
                "mapping_source": str(
                    stock.get("mapping_source")
                    or "deterministic"
                ),
            })
            if stock.get("mapping_source") == "model_resolved":
                item["mapping_source"] = "model_resolved"
            item["mention_count"] += int(
                stock.get("mention_count") or 1
            )
            item["authors"].update(stock.get("authors") or [])
            item["video_ids"].update(stock.get("video_ids") or [])
    else:
        evidence_keys = {}
        for video in batch.get("videos") or []:
            for stock in video.get("focus_stocks") or []:
                if stock.get("mapping_status") != "unique":
                    conflicts.append({
                        "code": str(stock.get("code") or ""),
                        "name": str(
                            stock.get("name")
                            or stock.get("raw_name")
                            or ""
                        ),
                        "mapping_status": str(
                            stock.get("mapping_status") or "unknown"
                        ),
                        "mention_count": 1,
                        "reason": "ambiguous_mapping",
                    })
                    continue
                code = str(stock.get("code") or "")
                if not code:
                    continue
                item = stocks.setdefault(code, {
                    "code": code,
                    "name": str(stock.get("name") or code),
                    "mention_count": 0,
                    "authors": set(),
                    "video_ids": set(),
                    "mapping_source": str(
                        stock.get("mapping_source")
                        or "deterministic"
                    ),
                })
                if stock.get("mapping_source") == "model_resolved":
                    item["mapping_source"] = "model_resolved"
                if video.get("author"):
                    item["authors"].add(str(video["author"]))
                if video.get("video_id"):
                    item["video_ids"].add(str(video["video_id"]))
                evidence_key = (
                    str(
                        video.get("video_id")
                        or video.get("content_sha256")
                        or ""
                    ),
                    code,
                )
                evidence_keys.setdefault(code, set()).add(evidence_key)
        for code, keys in evidence_keys.items():
            if code in stocks:
                stocks[code]["mention_count"] = len(keys)
    predictions = []
    for item in sorted(
        stocks.values(),
        key=lambda value: (-value["mention_count"], value["code"]),
    ):
        code = item["code"]
        context = _stock_context(research_context, code)
        tags = sorted({
            str(tag) for tag in (context.get("tags") or [])
            if tag
        })
        history = _history_summary(context.get("history"))
        risks = []
        if _stale_ladder(research_context):
            risks.append("stale_ladder")
        if "negative_follower" in tags:
            risks.append("negative_follower")
        if len(item["authors"]) < 2:
            risks.append("single_author")
        if not history["settled_count"]:
            risks.append("no_settled_history")
        if history["retrospective_settled_count"]:
            risks.append(
                "retrospective_history_available"
                if history["settled_count"]
                else "retrospective_history_only"
            )
        worst_drawdown = _as_float(
            history.get("worst_max_adverse_pct")
        )
        if worst_drawdown is not None and worst_drawdown <= -8:
            risks.append("historical_drawdown_gt_8pct")
        score = _priority_score(
            item["mention_count"],
            tags,
            history,
        )
        validation_focus = [
            "是否出现真实换手晋级",
            "是否从孤立抱团转为板块共振",
        ]
        if "ladder_3" in tags:
            validation_focus.append(
                "高位板是否得到同题材成员响应"
            )
        if "negative_follower" in tags:
            validation_focus.append(
                "负反馈是否连续开板并出现承接"
            )
        predictions.append({
            "code": code,
            "name": item["name"],
            "mention_count": item["mention_count"],
            "authors": sorted(item["authors"]),
            "video_ids": sorted(item["video_ids"]),
            "mapping_source": str(
                item.get("mapping_source")
                or "deterministic"
            ),
            "stage": "observation",
            "scenario": "observation_only",
            "priority": _priority(score),
            "priority_score": score,
            "ladder_tags": tags,
            "ladder_branches": list(
                context.get("branches") or []
            ),
            "history_summary": history,
            "risk_flags": sorted(set(risks)),
            "validation_focus": validation_focus,
            "invalidation_conditions": [
                "最新梯队未更新或数据时间倒退",
                "证据截止后出现未知新增信息",
                "候选代码无法唯一映射",
            ],
        })
    predictions.sort(
        key=lambda value: (
            -value["priority_score"],
            -value["mention_count"],
            value["code"],
        )
    )
    ladder_context = dict(research_context.get("ladder") or {})
    missing_fields = list(
        research_context.get("missing_fields") or []
    )
    if not ladder_context:
        missing_fields.append("live_ladder")
    if any(
        not item["history_summary"]["settled_count"]
        for item in predictions
    ):
        missing_fields.append("settled_outcomes")
    alias_resolution = (
        dict(batch.get("alias_resolution") or {})
        if isinstance(batch.get("alias_resolution"), dict)
        else {}
    )
    model_resolved_count = sum(
        1
        for item in alias_resolution.get("resolutions") or []
        if isinstance(item, dict)
        and item.get("decision") == "specific_stock"
        and item.get("validation_status") == "accepted"
    )
    non_stock_mentions = [
        item
        for item in alias_resolution.get("non_stock_mentions") or []
        if isinstance(item, dict)
    ]
    return {
        "snapshot_id": str(snapshot_id),
        "evidence_artifact_id": str(evidence_artifact_id),
        "predictions": predictions,
        "evidence_refs": list(dict.fromkeys(
            [
                str(evidence_artifact_id),
                *[
                    str(ref)
                    for ref in (batch.get("source_refs") or [])
                    if ref
                ],
            ]
        )),
        "knowledge_cutoff": str(
            research_context.get("knowledge_cutoff") or ""
        ),
        "ladder_context": ladder_context,
        "history_source_hash": stable_hash({
            code: _history_summary(
                _stock_context(research_context, code).get(
                    "history"
                )
            )
            for code in sorted(stocks)
        }),
        "conflicts": conflicts,
        "alias_resolution": alias_resolution,
        "model_resolved_count": model_resolved_count,
        "non_stock_mention_count": len(non_stock_mentions),
        "non_stock_mentions": non_stock_mentions,
        "missing_fields": sorted(set(missing_fields)),
        "observe_only": True,
        "not_a_trade_instruction": True,
    }


TRADE_LANGUAGE_RE = re.compile(
    r"(建议|立即|应当|应该|可以|请|计划|目标|直接)"
    r".{0,8}(买入|卖出|加仓|减仓|清仓|建仓|止损|止盈|仓位|下单)"
    r"|(?:^|[，。；\s])(买入|卖出|加仓|减仓|清仓|建仓|止损|止盈|下单)"
)
VALID_CODE_RE = re.compile(r"^\d{6}$")


def _parse_date(value):
    text = str(value or "").strip().replace("Z", "+00:00")
    if not text:
        return None
    try:
        return datetime.fromisoformat(text).date()
    except ValueError:
        try:
            return datetime.strptime(text[:10], "%Y-%m-%d").date()
        except ValueError:
            return None


def _string_values(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _string_values(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _string_values(item)


def build_verification_report(candidate, candidate_artifact_id):
    checks = []
    failures = []
    warnings = []
    counterexamples = []
    if candidate.get("evidence_refs"):
        checks.append("evidence_refs")
    else:
        failures.append("missing_evidence_refs")
    if candidate.get("observe_only") is True:
        checks.append("observe_only")
    else:
        failures.append("observe_only_required")
    if candidate.get("not_a_trade_instruction") is True:
        checks.append("not_a_trade_instruction")
    else:
        failures.append("trade_instruction_forbidden")
    if "missing_fields" in candidate:
        checks.append("missing_fields_reported")
    else:
        failures.append("missing_fields_required")
    for field in candidate.get("missing_fields") or []:
        warnings.append("missing_field:" + str(field))

    predictions = [
        item for item in (candidate.get("predictions") or [])
        if isinstance(item, dict)
    ]
    raw_codes = [
        str(item.get("code") or "").strip()
        for item in predictions
    ]
    duplicates = sorted({
        code for code in raw_codes if code and raw_codes.count(code) > 1
    })
    checks.append("unique_codes")
    for code in duplicates:
        failures.append("duplicate_code:" + code)
    if duplicates:
        counterexamples.append("候选存在重复代码")

    invalid_codes = sorted({
        code or "<empty>"
        for code in raw_codes
        if not VALID_CODE_RE.fullmatch(code)
    })
    checks.append("valid_codes")
    for code in invalid_codes:
        failures.append("invalid_code:" + code)
    if invalid_codes:
        counterexamples.append("候选存在非法股票代码")

    ladder = candidate.get("ladder_context")
    ladder = ladder if isinstance(ladder, dict) else {}
    ladder_date = _parse_date(ladder.get("trade_date"))
    if ladder_date is not None:
        checks.append("ladder_context_present")
    else:
        failures.append("ladder_context_missing")
        warnings.append("missing_field:live_ladder")
        counterexamples.append("候选缺少梯队上下文")

    cutoff = _parse_date(candidate.get("knowledge_cutoff"))
    if cutoff is not None:
        checks.append("history_cutoff_present")
    else:
        failures.append("history_cutoff_missing")

    freshness = ladder.get("freshness_days")
    try:
        freshness = int(freshness)
    except (TypeError, ValueError):
        freshness = (
            (cutoff - ladder_date).days
            if cutoff is not None and ladder_date is not None
            else None
        )
    if freshness is not None and freshness < 0:
        failures.append("ladder_after_cutoff")
        counterexamples.append(
            "候选使用了知识截止时间后的梯队"
        )
    elif ladder_date is not None and cutoff is not None:
        if ladder_date > cutoff or freshness < 0:
            failures.append("ladder_after_cutoff")
            counterexamples.append(
                "候选使用了知识截止时间后的梯队"
            )
        else:
            checks.append("ladder_not_after_cutoff")

    risk_ok = True
    focus_ok = True
    observation_ok = True
    history_ok = True
    expected_history_hash = candidate.get("history_source_hash")
    if not expected_history_hash:
        failures.append("history_source_hash_required")
    else:
        actual_history_hash = stable_hash({
            str(item.get("code") or ""): item.get("history_summary")
            for item in predictions
        })
        if actual_history_hash != expected_history_hash:
            failures.append("history_summary_integrity")
    for prediction in predictions:
        code = str(prediction.get("code") or "").strip()
        if not isinstance(prediction.get("history_summary"), dict):
            history_ok = False
            failures.append("history_summary_missing:" + code)
        if not isinstance(prediction.get("risk_flags"), list):
            risk_ok = False
            failures.append("risk_flags_missing:" + code)
        if not prediction.get("validation_focus"):
            focus_ok = False
            failures.append("validation_focus_missing:" + code)
        if (
            str(prediction.get("stage") or "") != "observation"
            or str(prediction.get("scenario") or "")
            != "observation_only"
        ):
            observation_ok = False
            failures.append("observation_stage_required:" + code)
    if risk_ok:
        checks.append("risk_flags_present")
    if focus_ok:
        checks.append("validation_focus_present")
    if observation_ok:
        checks.append("observation_stage")
    if history_ok:
        checks.append("history_summary_present")

    trade_values = [
        value for value in _string_values(candidate)
        if TRADE_LANGUAGE_RE.search(value)
    ]
    if trade_values:
        failures.append("trade_language_detected")
        counterexamples.append("候选包含交易指令语言")
    else:
        checks.append("no_trade_language")
    if not predictions:
        failures.append("no_predictions")
        warnings.append("no_predictions")
    return {
        "candidate_artifact_id": str(candidate_artifact_id),
        "verdict": "pass" if not failures else "fail",
        "checks": list(dict.fromkeys(checks)),
        "warnings": list(dict.fromkeys(warnings)),
        "counterexamples": list(dict.fromkeys(counterexamples)),
        "failures": list(dict.fromkeys(failures)),
    }


def build_main_summary(payload):
    candidate = payload.get("candidate") or {}
    verification = payload.get("verification") or {}
    priority_labels = {
        "high": "高优先级",
        "medium": "中优先级",
        "low": "低优先级",
    }
    ladder_labels = {
        "ladder_1": "首板",
        "ladder_2": "两板",
        "ladder_3": "三板",
        "ladder_4": "四板",
        "ladder_5": "五板",
        "ladder_6": "六板",
        "ladder_7": "七板",
        "ladder_8": "八板",
        "ladder_9": "九板",
        "branch_leader": "分支龙头",
        "capacity_anchor": "容量锚",
        "branch_representative": "分支代表",
        "negative_follower": "负反馈成员",
        "weight_anchor": "权重锚",
    }
    risk_labels = {
        "stale_ladder": "梯队滞后",
        "negative_follower": "负反馈成员",
        "single_author": "单一作者",
        "no_settled_history": "无已结算样本",
        "historical_drawdown_gt_8pct": "历史最大回撤超过8%",
        "retrospective_history_available": "另有历史回放样本",
        "retrospective_history_only": "仅有历史回放样本",
    }
    detail_lines = []
    predictions = list(candidate.get("predictions") or [])
    for item in (candidate.get("predictions") or [])[:6]:
        name = str(item.get("name") or item.get("code") or "")
        code = str(item.get("code") or "")
        parts = []
        priority = priority_labels.get(str(item.get("priority") or ""))
        if priority:
            parts.append(priority)
        ladder = [
            ladder_labels[tag]
            for tag in item.get("ladder_tags") or []
            if tag in ladder_labels
        ]
        if ladder:
            parts.append("、".join(ladder))
        risks = [
            risk_labels[flag]
            for flag in item.get("risk_flags") or []
            if flag in risk_labels
        ]
        if risks:
            parts.append("风险：" + "、".join(risks))
        detail_lines.append(
            "- {}（{}）：{}".format(
                name,
                code,
                "；".join(parts) if parts else "等待更多证据",
            )
        )
    overflow = predictions[6:]
    if overflow:
        codes = "、".join(
            str(item.get("code") or "")
            for item in overflow
        )
        detail_lines.append(
            "- 其余{}只{}（{}）".format(
                len(overflow),
                (
                    "均为低优先级候选，已折叠"
                    if all(
                        str(item.get("priority") or "") == "low"
                        for item in overflow
                    )
                    else "候选已折叠，请查看完整候选明细"
                ),
                codes,
            )
        )
    missing = list(payload.get("missing_fields") or [])
    missing_labels = {
        "live_ladder": "梯队数据",
        "settled_outcomes": "已结算结果",
        "code_history": "个股历史",
        "history": "历史结算(history)",
    }
    missing = [
        "其他未登记字段：" + str(item)
        if not str(item).startswith((
            "artifact_",
            "snapshot_",
            "run_",
            "missing_",
        )) and str(item) not in missing_labels
        else str(item)
        for item in missing
    ]
    lines = [
        "龙头证据研究完成，结论保持观察，共{}只。".format(
            len(predictions)
        ),
        "候选：" + (
            "\n" + "\n".join(detail_lines)
            if detail_lines
            else "暂无"
        ),
        "验收：" + (
            "通过"
            if verification.get("verdict") == "pass"
            else "未通过"
            if verification.get("verdict") == "fail"
            else "待确认"
        ),
    ]
    model_resolved_count = int(
        candidate.get("model_resolved_count") or 0
    )
    if model_resolved_count:
        lines.insert(
            1,
            "模型辅助消歧：{}只已进入观察候选。".format(
                model_resolved_count
            ),
        )
    conflicts = [
        str(
            item.get("name")
            or item.get("raw_name")
            or item.get("code")
            or ""
        )
        for item in (candidate.get("conflicts") or [])
        if isinstance(item, dict)
    ]
    conflicts = [item for item in conflicts if item]
    if conflicts:
        lines.append("待确认映射：" + "、".join(conflicts))
    if missing:
        lines.append(
            "缺失：" + "、".join(
                missing_labels.get(str(item), str(item))
                for item in missing
            )
        )
    lines.append("下一步：等待行情梯队和结算样本，不生成交易指令。")
    return "\n".join(lines)


class LeaderStrategySandboxRuntime:
    def __init__(self, sandbox_root=None, context_reader=None):
        self.store = (
            LeaderSandboxStore(sandbox_root)
            if sandbox_root is not None
            else None
        )
        self.context_reader = context_reader

    def run(self, agent_id, contract):
        inputs = contract.get("inputs") or {}
        upstream = contract.get("upstream") or {}
        evidence_result = upstream.get("evidence") or {}
        knowledge_result = upstream.get("knowledge") or {}
        batch = (
            evidence_result.get("artifact_content")
            or inputs.get("evidence")
            or {}
        )
        evidence_artifact_id = (
            (evidence_result.get("artifact") or {}).get("artifact_id")
            or inputs.get("evidence_artifact_id")
            or ""
        )
        knowledge_cutoff = _knowledge_cutoff(batch, inputs)
        codes = _batch_codes(batch)
        if not knowledge_cutoff:
            yield {
                "agent_id": agent_id,
                "error": {
                    "code": "knowledge_cutoff_missing",
                    "message": "龙头候选缺少证据知识截止时间",
                },
                "heartbeat_at": _timestamp(),
                "last_progress_at": _timestamp(),
            }
            return
        requested_cutoff = _normalized_cutoff(knowledge_cutoff)
        evidence_cutoff = _normalized_cutoff(
            _knowledge_cutoff(batch, {})
        )
        evidence_videos = [
            video for video in (batch.get("videos") or [])
            if isinstance(video, dict)
        ]
        if (
            requested_cutoff is None
            or (evidence_videos and evidence_cutoff is None)
            or (
                evidence_cutoff is not None
                and requested_cutoff > evidence_cutoff
            )
        ):
            yield {
                "agent_id": agent_id,
                "error": {
                    "code": "knowledge_cutoff_invalid",
                    "message": "知识截止时间无效或晚于证据发布时间",
                },
                "heartbeat_at": _timestamp(),
                "last_progress_at": _timestamp(),
            }
            return
        research_context = {}
        if self.context_reader is not None:
            try:
                research_context = self.context_reader(
                    codes,
                    knowledge_cutoff,
                )
                if not isinstance(research_context, dict):
                    raise ValueError("context_reader_returned_non_object")
                actual_cutoff = _normalized_cutoff(
                    research_context.get("knowledge_cutoff")
                )
                if actual_cutoff != requested_cutoff:
                    raise ValueError("leader_context_cutoff_mismatch")
                ladder_date = (
                    (research_context.get("ladder") or {})
                    .get("trade_date")
                )
                if (
                    ladder_date
                    and _normalized_cutoff(ladder_date)
                    is not None
                    and _normalized_cutoff(ladder_date).date()
                    > requested_cutoff.date()
                ):
                    raise ValueError("leader_context_future_ladder")
            except Exception as exc:
                detail = str(exc).strip() or type(exc).__name__
                yield {
                    "agent_id": agent_id,
                    "error": {
                        "code": "leader_context_failed",
                        "message": detail[:160],
                    },
                    "heartbeat_at": _timestamp(),
                    "last_progress_at": _timestamp(),
                }
                return
        now = _timestamp()
        yield {
            "agent_id": agent_id,
            "stage": "leader_candidate",
            "current_step": "生成龙头观察候选",
            "progress_signature": "leader:candidate",
            "heartbeat_at": now,
            "last_progress_at": now,
        }
        report = build_leader_candidate(
            batch=batch,
            snapshot_id=str(inputs.get("snapshot_id") or ""),
            evidence_artifact_id=str(evidence_artifact_id),
            research_context=research_context,
        )
        knowledge_artifact_id = (
            (knowledge_result.get("artifact") or {}).get("artifact_id")
            or ""
        )
        if knowledge_artifact_id:
            report["knowledge_artifact_id"] = knowledge_artifact_id
            report["evidence_refs"].append(knowledge_artifact_id)
        report["evidence_refs"].extend(
            str(ref) for ref in (batch.get("source_refs") or [])
            if ref
        )
        report["evidence_refs"] = list(dict.fromkeys(
            ref for ref in report["evidence_refs"] if ref
        ))
        if research_context.get("ladder"):
            report["ladder_source"] = (
                "research/reports/" + str(
                    (research_context["ladder"] or {}).get(
                        "source_file"
                    ) or ""
                )
            )
        if self.store is not None:
            self.store.save_candidate(
                contract.get("run_id"),
                report,
            )
        now = _timestamp()
        yield {
            "agent_id": agent_id,
            "stage": "completed",
            "current_step": "龙头观察候选完成",
            "progress_signature": "completed",
            "heartbeat_at": now,
            "last_progress_at": now,
            "result": {
                "status": "succeeded",
                "summary": "生成{}个龙头观察候选".format(
                    len(report["predictions"])
                ),
                "artifact_type": "leader_prediction_candidate",
                "artifact_content": report,
                "evidence_refs": report["evidence_refs"],
            },
        }


class LeaderVerificationSandboxRuntime:
    def __init__(self, sandbox_root=None):
        self.store = (
            LeaderSandboxStore(sandbox_root)
            if sandbox_root is not None
            else None
        )

    def run(self, agent_id, contract):
        upstream = contract.get("upstream") or {}
        leader = upstream.get("leader") or {}
        candidate = leader.get("artifact_content") or {}
        candidate_artifact_id = (
            (leader.get("artifact") or {}).get("artifact_id") or ""
        )
        now = _timestamp()
        yield {
            "agent_id": agent_id,
            "stage": "leader_verification",
            "current_step": "检查龙头候选边界",
            "progress_signature": "leader:verify",
            "heartbeat_at": now,
            "last_progress_at": now,
        }
        report = build_verification_report(
            candidate=candidate,
            candidate_artifact_id=candidate_artifact_id,
        )
        if self.store is not None:
            self.store.save_verification(
                contract.get("run_id"),
                report,
            )
        now = _timestamp()
        yield {
            "agent_id": agent_id,
            "stage": "completed",
            "current_step": "龙头候选验收完成",
            "progress_signature": "completed",
            "heartbeat_at": now,
            "last_progress_at": now,
            "result": {
                "status": "succeeded",
                "summary": "验收结论：" + report["verdict"],
                "artifact_type": "verification_report",
                "artifact_content": report,
                "evidence_refs": [candidate_artifact_id],
            },
        }


class MainSummarySandboxRuntime:
    def run(self, agent_id, contract):
        upstream = contract.get("upstream") or {}
        ladder_publish = upstream.get("ladder_publish") or {}
        ladder_publish_content = (
            ladder_publish.get("artifact_content") or {}
        )
        if ladder_publish:
            if not ladder_publish_content.get("ok"):
                yield {
                    "agent_id": agent_id,
                    "error": {
                        "code": "leader_ladder_publish_failed",
                        "message": "梯队发布未完成，不生成正常研究汇总",
                    },
                    "heartbeat_at": _timestamp(),
                    "last_progress_at": _timestamp(),
                }
                return
            brief = str(
                ladder_publish_content.get("wechat_brief")
                or "梯队发布完成，等待下一次行情验证。"
            )
            artifact_id = (
                (ladder_publish.get("artifact") or {}).get(
                    "artifact_id"
                )
                or ""
            )
            now = _timestamp()
            yield {
                "agent_id": agent_id,
                "stage": "completed",
                "current_step": "主Agent汇总完成",
                "progress_signature": "completed",
                "heartbeat_at": now,
                "last_progress_at": now,
                "result": {
                    "status": "succeeded",
                    "summary": brief,
                    "artifact_type": "document_result",
                    "artifact_content": {
                        "title": "龙头梯队发布汇总",
                        "body": brief,
                        "citations": [artifact_id] if artifact_id else [],
                    },
                    "evidence_refs": [artifact_id] if artifact_id else [],
                },
            }
            return
        leader = upstream.get("leader") or {}
        verification = upstream.get("verification") or {}
        verification_content = (
            verification.get("artifact_content") or {}
        )
        if verification_content.get("verdict") != "pass":
            yield {
                "agent_id": agent_id,
                "error": {
                    "code": "leader_verification_failed",
                    "message": "独立验收未通过，不发布正常研究汇总",
                },
                "heartbeat_at": _timestamp(),
                "last_progress_at": _timestamp(),
            }
            return
        summary = build_main_summary({
            "candidate": leader.get("artifact_content") or {},
            "verification": verification.get("artifact_content") or {},
            "missing_fields": (
                (leader.get("artifact_content") or {}).get(
                    "missing_fields"
                )
                or []
            ),
        })
        now = _timestamp()
        leader_artifact_id = (
            (leader.get("artifact") or {}).get("artifact_id") or ""
        )
        verification_artifact_id = (
            (verification.get("artifact") or {}).get("artifact_id") or ""
        )
        citations = [
            item
            for item in (
                leader_artifact_id,
                verification_artifact_id,
            )
            if item
        ]
        yield {
            "agent_id": agent_id,
            "stage": "completed",
            "current_step": "主Agent汇总完成",
            "progress_signature": "completed",
            "heartbeat_at": now,
            "last_progress_at": now,
            "result": {
                "status": "succeeded",
                "summary": summary,
                "artifact_type": "document_result",
                "artifact_content": {
                    "title": "龙头研究汇总",
                    "body": summary,
                    "citations": citations,
                },
                "evidence_refs": citations,
            },
        }


__all__ = [
    "LeaderSandboxStore",
    "LeaderStrategySandboxRuntime",
    "LeaderVerificationSandboxRuntime",
    "MainSummarySandboxRuntime",
    "build_leader_candidate",
    "build_verification_report",
    "build_main_summary",
]
