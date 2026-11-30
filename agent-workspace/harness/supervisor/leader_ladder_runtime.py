# -*- coding: utf-8 -*-
"""龙头梯队上下文、综合、验收、发布 Runtime。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

from .leader_ladder_publish import (
    build_wechat_brief,
    publish_leader_ladder,
    validate_leader_ladder,
)
from .leader_ladder_relation_graph import (
    project_relation_graph,
    validate_relation_graph,
)

_SAFE_SYNTHESIS_ERROR_CODES = frozenset({
    "leader_ladder_ai_provider_error",
    "leader_ladder_ai_parse_error",
    "leader_ladder_ai_repair_error",
    "leader_ladder_ai_empty_response",
})


def _timestamp():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _artifact(upstream, node_id):
    item = (upstream or {}).get(node_id) or {}
    content = item.get("artifact_content")
    return content if isinstance(content, dict) else {}


def _error_event(agent_id, code, message):
    now = _timestamp()
    return {
        "agent_id": agent_id,
        "error": {
            "code": str(code or "leader_ladder_failed"),
            "message": str(message or "龙头梯队任务失败")[:300],
        },
        "heartbeat_at": now,
        "last_progress_at": now,
    }


def _evidence_refs(context, candidate=None):
    refs = []
    candidate = candidate if isinstance(candidate, dict) else {}
    for item in candidate.get("evidence_refs") or []:
        if item not in refs:
            refs.append(item)
    batch_ids = list((context or {}).get("batch_ids") or [])
    videos = list((context or {}).get("videos") or [])
    for video in videos:
        batch_id = next(
            (
                str(value)
                for value in batch_ids
                if value
            ),
            "",
        )
        video_id = str(video.get("video_id") or "")
        digest = str(video.get("content_sha256") or "")
        if batch_id and video_id:
            ref = "research/inbox/" + batch_id + ":video_" + video_id
            if digest:
                ref += ":" + digest
            if ref not in refs:
                refs.append(ref)
    if not refs:
        for batch_id in batch_ids:
            ref = "research/inbox/" + str(batch_id)
            if ref not in refs:
                refs.append(ref)
    return refs


def _normalize_ladder_detail(value):
    if isinstance(value, dict):
        return value
    grouped = {}
    if not isinstance(value, list):
        return grouped
    for index, item in enumerate(value):
        if not isinstance(item, dict):
            continue
        try:
            height = int(
                item.get("board_count")
                or item.get("height")
                or 0
            )
        except (TypeError, ValueError):
            height = 0
        stage = (
            "board_" + str(height)
            if height > 0
            else "unclassified"
        )
        normalized = dict(item)
        if not normalized.get("code") and normalized.get("stock_code"):
            normalized["code"] = str(normalized["stock_code"])
        grouped.setdefault(stage, []).append(normalized)
    return grouped


def _synthesized_brief(candidate):
    names = [
        str(item.get("name") or item.get("branch_id") or "")
        for item in (candidate.get("branches") or [])
        if isinstance(item, dict)
    ]
    names = [item for item in names if item]
    if names:
        return "重点分支：" + "、".join(names[:4]) + "；继续观察强弱和扩散。"
    return "视频证据、当日行情与历史资料已合并，保留动态观察。"


def enrich_leader_ladder_candidate(candidate, context):
    """补齐发布所需的上下文字段，但不预设题材或结论。"""
    source = candidate if isinstance(candidate, dict) else {}
    result = dict(source)
    market = (context or {}).get("market")
    result["trade_date"] = (context or {}).get("trade_date") or ""
    result["knowledge_cutoff"] = (
        (context or {}).get("knowledge_cutoff") or ""
    )
    result["market"] = (
        dict(market) if isinstance(market, dict) else {}
    )
    for field in (
        "requested_trade_date",
        "requested_date_adjusted",
        "date_adjustment_reason",
        "source_dates",
        "all_source_dates",
        "experience_source_dates",
        "content_role_counts",
        "duplicate_videos",
        "duplicate_video_count",
        "primary_source_date",
        "older_source_dates",
        "mixed_date_batch",
    ):
        result[field] = (context or {}).get(field)
    result["ladder_detail"] = _normalize_ladder_detail(
        result.get("ladder_detail")
    )
    result["branches"] = list(result.get("branches") or [])
    result["evidence_refs"] = _evidence_refs(context, result)
    result["as_of"] = (
        result["market"].get("as_of")
        if isinstance(result["market"], dict)
        else ""
    )
    result["source"] = list(result["evidence_refs"])
    result["data_gaps"] = list(result.get("data_missing") or [])
    result["observation_only"] = [
        dict(item)
        for stage in result["ladder_detail"].values()
        if isinstance(stage, list)
        for item in stage
        if isinstance(item, dict)
    ]
    result["schema_version"] = "leader_ladder_research_v1"
    for field in (
        "facts",
        "author_claims",
        "source_date_notes",
        "content_role_notes",
        "inferences",
        "data_missing",
        "conflicts",
    ):
        value = result.get(field)
        result[field] = list(value) if isinstance(value, list) else []
    if not isinstance(result.get("brief"), str) or not result["brief"].strip():
        result["brief"] = _synthesized_brief(result)
    if result.get("mixed_date_batch"):
        primary = str(result.get("primary_source_date") or "")
        older = [
            str(item)
            for item in (result.get("older_source_dates") or [])
            if item
        ]
        note = (
            "本批包含多个来源日期，主判断按 "
            + primary
            + "，较早日期 "
            + "、".join(older)
            + " 仅作历史背景。"
        )
        if note not in result["brief"]:
            result["brief"] = result["brief"].rstrip() + " " + note
    experience_count = sum(
        1
        for video in ((context or {}).get("videos") or [])
        if isinstance(video, dict)
        and video.get("content_role") == "experience_note"
    )
    if experience_count:
        note = (
            "另有 "
            + str(experience_count)
            + " 条经验分享或精华内容仅作知识背景，"
            "未计入主交易日盘面。"
        )
        if note not in result["brief"]:
            result["brief"] = result["brief"].rstrip() + " " + note
    duplicate_count = int(
        (context or {}).get("duplicate_video_count") or 0
    )
    if duplicate_count:
        note = "已去除 " + str(duplicate_count) + " 条重复视频。"
        if note not in result["brief"]:
            result["brief"] = result["brief"].rstrip() + " " + note
    result["recommended_action"] = "observe_only"
    result["not_a_trade_instruction"] = True
    result.setdefault("strategy_id", "ai_autonomous_v1")
    result.setdefault("strategy_version", "1.0.0")
    result.setdefault("experiment_id", None)
    return result


class ResearchEventWriter:
    """通过固定 CLI 写入研究发布事件。"""

    def __init__(
        self,
        project_root,
        python_executable=None,
        runner=None,
    ):
        self.project_root = Path(project_root).resolve()
        self.python_executable = str(
            python_executable or sys.executable
        )
        self.runner = runner or subprocess.run

    def __call__(self, payload):
        fd, input_path = tempfile.mkstemp(
            prefix="leader-ladder-event-",
            suffix=".json",
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(
                    payload,
                    handle,
                    ensure_ascii=False,
                    sort_keys=True,
                )
                handle.flush()
                os.fsync(handle.fileno())
            completed = self.runner(
                [
                    self.python_executable,
                    "-X",
                    "utf8",
                    str(
                        self.project_root
                        / "tools"
                        / "research_cli.py"
                    ),
                    "--db",
                    str(
                        self.project_root
                        / "research"
                        / "knowledge.db"
                    ),
                    "event-create",
                    "--input",
                    input_path,
                ],
                shell=False,
                capture_output=True,
                text=True,
                timeout=120,
            )
            if getattr(completed, "returncode", None) != 0:
                detail = str(
                    getattr(completed, "stderr", "") or ""
                )[:300]
                raise RuntimeError(
                    "research_event_write_failed:" + detail
                )
            return {"ok": True}
        finally:
            try:
                Path(input_path).unlink(missing_ok=True)
            except OSError:
                pass


class LeaderLadderContextRuntime:
    def __init__(self, context_reader):
        self.context_reader = context_reader

    def read(self, inputs):
        context = self.context_reader(dict(inputs or {}))
        if not isinstance(context, dict):
            raise ValueError("leader_ladder_context_invalid")
        return context

    def run(self, agent_id, contract):
        inputs = dict((contract or {}).get("inputs") or {})
        now = _timestamp()
        yield {
            "agent_id": agent_id,
            "stage": "leader_ladder_context",
            "current_step": "聚合视频证据、行情和历史梯队",
            "progress_signature": "leader:ladder:context",
            "heartbeat_at": now,
            "last_progress_at": now,
        }
        try:
            context = self.read(inputs)
            if not isinstance(context, dict):
                raise ValueError("leader_ladder_context_invalid")
            for field in (
                "trade_date",
                "knowledge_cutoff",
                "market",
                "context_hash",
            ):
                if not context.get(field):
                    raise ValueError(
                        "leader_ladder_context_missing:" + field
                    )
        except Exception as exc:
            yield _error_event(
                agent_id,
                "leader_ladder_context_failed",
                type(exc).__name__,
            )
            return
        yield {
            "agent_id": agent_id,
            "stage": "completed",
            "current_step": "当日研究上下文完成",
            "progress_signature": "completed",
            "heartbeat_at": _timestamp(),
            "last_progress_at": _timestamp(),
            "result": {
                "status": "succeeded",
                "summary": (
                    "已聚合"
                    + str(len(context.get("videos") or []))
                    + "个视频、"
                    + str(len(context.get("batch_ids") or []))
                    + "个批次和当日行情。"
                ),
                "artifact_type": "leader_ladder_context",
                "artifact_content": context,
                "evidence_refs": _evidence_refs(context),
            },
        }


class LeaderLadderSynthesisRuntime:
    def __init__(self, ai_reader):
        self.ai_reader = ai_reader

    def synthesize(self, context):
        candidate = self.ai_reader(context)
        if not isinstance(candidate, dict):
            raise ValueError("leader_ladder_ai_invalid_response")
        candidate = enrich_leader_ladder_candidate(candidate, context)
        candidate = project_relation_graph(candidate, context)
        validate_leader_ladder(candidate, context)
        validate_relation_graph(
            candidate.get("relation_graph"),
            mentioned_stock_codes=candidate.get(
                "mentioned_stock_codes"
            ),
        )
        return candidate

    def run(self, agent_id, contract):
        context = _artifact(
            (contract or {}).get("upstream"),
            "ladder_context",
        )
        now = _timestamp()
        yield {
            "agent_id": agent_id,
            "stage": "leader_ladder_synthesis",
            "current_step": "结合证据和行情自主生成梯队",
            "progress_signature": "leader:ladder:synthesis",
            "heartbeat_at": now,
            "last_progress_at": now,
        }
        try:
            candidate = self.synthesize(context)
        except Exception as exc:
            error_message = str(exc)
            if (
                error_message not in _SAFE_SYNTHESIS_ERROR_CODES
                and not error_message.startswith("relation_")
            ):
                error_message = type(exc).__name__
            yield _error_event(
                agent_id,
                "leader_ladder_synthesis_failed",
                error_message,
            )
            return
        market = candidate.get("market") or {}
        yield {
            "agent_id": agent_id,
            "stage": "completed",
            "current_step": "龙头梯队候选生成完成",
            "progress_signature": "completed",
            "heartbeat_at": _timestamp(),
            "last_progress_at": _timestamp(),
            "result": {
                "status": "succeeded",
                "summary": (
                    "生成"
                    + str(len(candidate.get("branches") or []))
                    + "个动态分支，最高"
                    + str(market.get("max_height") or "未知")
                    + "板。"
                ),
                "artifact_type": "leader_ladder_candidate",
                "artifact_content": candidate,
                "evidence_refs": candidate.get("evidence_refs") or [],
            },
        }


class LeaderLadderVerificationRuntime:
    def __init__(self, validator=None):
        self.validator = validator or validate_leader_ladder

    def verify(self, candidate, context):
        projected = project_relation_graph(candidate, context)
        self.validator(projected, context)
        validate_relation_graph(
            projected.get("relation_graph"),
            mentioned_stock_codes=projected.get(
                "mentioned_stock_codes"
            ),
        )
        return {
            "verdict": "pass",
            "checks": [
                "market_as_of_matches_context",
                "knowledge_cutoff_matches_context",
                "stock_codes_unique_and_valid",
                "evidence_refs_present",
                "no_trade_instruction_language",
                "relation_graph_schema_valid",
                "relation_diff_matches_graphs",
            ],
            "failures": [],
            "counterexamples": [],
        }

    def run(self, agent_id, contract):
        upstream = (contract or {}).get("upstream") or {}
        context = _artifact(upstream, "ladder_context")
        candidate = _artifact(upstream, "ladder_synthesis")
        now = _timestamp()
        yield {
            "agent_id": agent_id,
            "stage": "leader_ladder_verification",
            "current_step": "独立验收梯队候选",
            "progress_signature": "leader:ladder:verify",
            "heartbeat_at": now,
            "last_progress_at": now,
        }
        try:
            report = self.verify(candidate, context)
        except Exception as exc:
            yield _error_event(
                agent_id,
                "leader_ladder_verification_failed",
                str(exc)[:300],
            )
            return
        yield {
            "agent_id": agent_id,
            "stage": "completed",
            "current_step": "梯队候选验收通过",
            "progress_signature": "completed",
            "heartbeat_at": _timestamp(),
            "last_progress_at": _timestamp(),
            "result": {
                "status": "succeeded",
                "summary": "梯队候选通过确定性验收。",
                "artifact_type": "leader_ladder_verification_report",
                "artifact_content": report,
                "evidence_refs": candidate.get("evidence_refs") or [],
            },
        }


class LeaderLadderPublishRuntime:
    def __init__(self, publisher, reports_dir, event_writer=None):
        self.publisher = publisher
        self.reports_dir = Path(reports_dir)
        self.event_writer = event_writer

    def publish(self, candidate, context):
        return self.publisher(
            candidate,
            context,
            self.reports_dir,
            event_writer=self.event_writer,
        )

    def run(self, agent_id, contract):
        upstream = (contract or {}).get("upstream") or {}
        context = _artifact(upstream, "ladder_context")
        candidate = _artifact(upstream, "ladder_synthesis")
        verification = _artifact(upstream, "ladder_verify")
        if verification.get("verdict") != "pass":
            yield _error_event(
                agent_id,
                "leader_ladder_publish_blocked",
                "梯队候选未通过独立验收",
            )
            return
        now = _timestamp()
        yield {
            "agent_id": agent_id,
            "stage": "leader_ladder_publish",
            "current_step": "原子发布梯队并写研究事件",
            "progress_signature": "leader:ladder:publish",
            "heartbeat_at": now,
            "last_progress_at": now,
        }
        try:
            result = self.publish(candidate, context)
        except Exception as exc:
            yield _error_event(
                agent_id,
                "leader_ladder_publish_failed",
                str(exc)[:300],
            )
            return
        if not isinstance(result, dict) or not result.get("ok"):
            yield _error_event(
                agent_id,
                "leader_ladder_publish_failed",
                "发布或研究事件写入失败",
            )
            return
        brief = (
            str(result.get("wechat_brief") or "")
            if result.get("published")
            else ""
        )
        yield {
            "agent_id": agent_id,
            "stage": "completed",
            "current_step": "梯队发布完成",
            "progress_signature": "completed",
            "heartbeat_at": _timestamp(),
            "last_progress_at": _timestamp(),
            "result": {
                "status": "succeeded",
                "summary": (
                    "梯队第"
                    + str(result.get("revision") or 0)
                    + "版已发布。"
                    if result.get("published")
                    else "相同研究上下文已存在，本次不重复发布。"
                ),
                "artifact_type": "ladder_publish_result",
                "artifact_content": {
                    **result,
                    "wechat_brief": brief,
                },
                "evidence_refs": candidate.get("evidence_refs") or [],
            },
        }


__all__ = [
    "LeaderLadderContextRuntime",
    "LeaderLadderPublishRuntime",
    "LeaderLadderSynthesisRuntime",
    "LeaderLadderVerificationRuntime",
    "ResearchEventWriter",
    "build_wechat_brief",
    "enrich_leader_ladder_candidate",
]
