# -*- coding: utf-8 -*-
"""龙头梯队验收、原子发布与研究事件简报。"""

from __future__ import annotations

import json
import hashlib
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .leader_ladder_relation_graph import (
    RELATION_SCHEMA_VERSION,
    diff_relation_graphs,
    project_relation_graph,
    relation_graph_hash,
    validate_relation_graph,
)


_CONTEXT_HASH_RE = re.compile(r"^[0-9a-f]{64}$")
_TRADE_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ERROR_PREFIX = "leader_ladder_validation_failed:"


def _value(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _plain(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_plain(item) for item in value]
    if hasattr(value, "__dict__"):
        return {
            str(key): _plain(item)
            for key, item in vars(value).items()
        }
    return str(value)


def _context_hash(value: Any) -> str:
    text = str(value or "").strip()
    if not _CONTEXT_HASH_RE.fullmatch(text):
        raise ValueError(_ERROR_PREFIX + "context_hash_invalid")
    return text


def _trade_date(value: Any) -> str:
    text = str(value or "").strip()
    if not _TRADE_DATE_RE.fullmatch(text):
        raise ValueError(_ERROR_PREFIX + "trade_date_invalid")
    try:
        datetime.strptime(text, "%Y-%m-%d")
    except ValueError as exc:
        raise ValueError(
            _ERROR_PREFIX + "trade_date_invalid"
        ) from exc
    return text


def validate_leader_ladder(candidate: Any, context: Any) -> list[str]:
    """校验候选梯队；通过返回空列表，失败抛出固定前缀异常。"""
    errors = []
    if not isinstance(candidate, dict):
        errors.append("candidate_not_object")
    market = _value(candidate, "market")
    context_market = _value(context, "market")
    if _value(market, "as_of") != _value(
        context_market,
        "as_of",
    ):
        errors.append("market_as_of_mismatch")
    if _value(candidate, "knowledge_cutoff") != _value(
        context,
        "knowledge_cutoff",
    ):
        errors.append("knowledge_cutoff_mismatch")
    if _value(candidate, "trade_date") != _value(
        context,
        "trade_date",
    ):
        errors.append("trade_date_mismatch")
    try:
        _trade_date(_value(context, "trade_date"))
    except ValueError as exc:
        errors.append(str(exc).split(":", 1)[1])

    ladder = _value(candidate, "ladder_detail")
    if not isinstance(ladder, dict):
        errors.append("ladder_detail_not_dict")
    else:
        seen = set()
        for stage, items in ladder.items():
            if not isinstance(stage, str) or not stage.strip():
                errors.append("ladder_stage_invalid")
            if not isinstance(items, (list, tuple)):
                errors.append("ladder_items_not_list")
                continue
            for item in items:
                code = _value(item, "code")
                if code is None:
                    code = _value(item, "stock_code")
                if (
                    not isinstance(code, str)
                    or len(code) != 6
                    or not code.isdigit()
                ):
                    errors.append("invalid_stock_code")
                elif code in seen:
                    errors.append("duplicate_stock_code")
                else:
                    seen.add(code)

    evidence = _value(candidate, "evidence_refs")
    if not isinstance(evidence, (list, tuple)) or not evidence:
        errors.append("evidence_refs_required")
    if _value(candidate, "not_a_trade_instruction") is not True:
        errors.append("not_a_trade_instruction_required")
    if errors:
        raise ValueError(
            _ERROR_PREFIX + ",".join(dict.fromkeys(errors))
        )
    return []


def _format_height(value: Any) -> str:
    text = str(value if value is not None else "").strip()
    if not text:
        return "板行情字段缺失"
    return text if text.endswith("板") else text + "板"


def build_wechat_brief(candidate: Any, revision: int) -> str:
    """生成只含观察信息的中文微信简报。"""
    market = _value(candidate, "market")
    sentiment = (
        market.get("sentiment")
        if isinstance(market, dict)
        and isinstance(market.get("sentiment"), dict)
        else {}
    )
    trade_date = str(_value(candidate, "trade_date") or "未知日期")
    phase = str(
        _value(market, "phase")
        or sentiment.get("phase")
        or "字段缺失"
    )
    max_height = (
        _value(market, "max_height")
        or sentiment.get("max_height")
    )
    brief = _value(candidate, "brief")
    if not isinstance(brief, str) or not brief.strip():
        brief = "主要分支和龙头根据当日行情与视频证据重排，保持观察。"
    return (
        f"【龙头梯队】{trade_date} r{int(revision)} 已更新\n"
        f"最高{_format_height(max_height)}，"
        f"情绪{phase}。\n"
        f"{brief}\n"
        "研究整理，不构成交易指令。"
    )


def _write_bytes_atomic(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(
        prefix=path.name + ".",
        suffix=".tmp",
        dir=str(path.parent),
    )
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(str(temp_path), str(path))
    except Exception:
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _archive_path(reports_dir: Path, trade_date: str, revision: int) -> Path:
    return (
        reports_dir
        / "archive"
        / trade_date
        / (f"{trade_date}_hot_sector_ladder_r{revision:03d}.json")
    )


def publish_leader_ladder(
    candidate: Any,
    context: Any,
    reports_dir: Any,
    event_writer=None,
) -> dict:
    """验收并原子发布梯队快照，返回幂等或修订结果。"""
    candidate = project_relation_graph(candidate, context)
    validate_leader_ladder(candidate, context)
    validate_relation_graph(
        _value(candidate, "relation_graph"),
        mentioned_stock_codes=_value(
            candidate,
            "mentioned_stock_codes",
        ),
    )
    trade_date = _trade_date(_value(context, "trade_date"))
    context_hash = _context_hash(_value(context, "context_hash"))
    reports_path = Path(reports_dir).resolve()
    reports_path.mkdir(parents=True, exist_ok=True)
    filename = f"{trade_date}_hot_sector_ladder.json"
    canonical = reports_path / filename

    existing_bytes = None
    existing = None
    if canonical.exists():
        existing_bytes = canonical.read_bytes()
        try:
            existing = json.loads(existing_bytes.decode("utf-8"))
        except (UnicodeError, json.JSONDecodeError) as exc:
            raise ValueError(
                _ERROR_PREFIX + "existing_report_invalid"
            ) from exc
        if not isinstance(existing, dict):
            raise ValueError(
                _ERROR_PREFIX + "existing_report_invalid"
            )
        revision = existing.get("revision")
        if (
            not isinstance(revision, int)
            or isinstance(revision, bool)
            or revision < 1
        ):
            raise ValueError(
                _ERROR_PREFIX + "existing_revision_invalid"
            )
        if existing.get("context_hash") == context_hash:
            return {
                "ok": True,
                "published": False,
                "duplicate": True,
                "revision": revision,
                "path": str(canonical),
                "context_hash": context_hash,
                "wechat_brief": "",
                "event_ok": None,
                "archive_path": "",
            }
    else:
        revision = 0

    next_revision = int(revision) + 1
    previous_graph = (
        existing.get("relation_graph")
        if isinstance(existing, dict)
        else None
    )
    if not isinstance(previous_graph, dict):
        previous_graph = {
            "schema_version": RELATION_SCHEMA_VERSION,
            "nodes": [],
            "edges": [],
        }
    validate_relation_graph(previous_graph)
    relation_graph = candidate["relation_graph"]
    relation_changes = diff_relation_graphs(
        previous_graph,
        relation_graph,
        trade_date=trade_date,
        previous_revision=int(revision),
        current_revision=next_revision,
    )
    graph_hash = relation_graph_hash(relation_graph)
    previous_graph_hash = (
        relation_graph_hash(previous_graph)
        if previous_graph.get("nodes") or previous_graph.get("edges")
        else ""
    )
    candidate["relation_changes"] = relation_changes
    candidate["graph_hash"] = graph_hash
    candidate["previous_graph_hash"] = previous_graph_hash
    archive_path = (
        _archive_path(reports_path, trade_date, int(revision))
        if existing_bytes is not None
        else None
    )
    if archive_path is not None:
        _write_bytes_atomic(archive_path, existing_bytes)

    published_at = datetime.now(timezone.utc).isoformat(
        timespec="seconds"
    )
    payload = _plain(candidate)
    if not isinstance(payload, dict):
        raise ValueError(_ERROR_PREFIX + "candidate_not_object")
    payload["revision"] = next_revision
    payload["context_hash"] = context_hash
    payload["published_at"] = published_at
    payload["relation_schema_version"] = RELATION_SCHEMA_VERSION
    payload["relation_graph"] = relation_graph
    payload["relation_changes"] = relation_changes
    payload["graph_hash"] = graph_hash
    payload["previous_graph_hash"] = previous_graph_hash
    encoded = (
        json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            indent=2,
        )
        + "\n"
    ).encode("utf-8")
    _write_bytes_atomic(canonical, encoded)
    snapshot_sha256 = hashlib.sha256(encoded).hexdigest()

    event_payload = {
        "event_type": "hot_sector_ladder_published",
        "event_date": trade_date,
        "payload": {
            "snapshot": "research/reports/" + filename,
            "revision": next_revision,
            "context_hash": context_hash,
            "strategy_id": str(
                _value(candidate, "strategy_id")
                or "ai_autonomous_v1"
            ),
            "strategy_version": str(
                _value(candidate, "strategy_version")
                or "1.0.0"
            ),
            "experiment_id": _value(
                candidate,
                "experiment_id",
            ),
            "batch_ids": _plain(
                _value(context, "batch_ids", [])
            ),
            "evidence_refs": _plain(
                _value(candidate, "evidence_refs", [])
            ),
            "published_at": published_at,
            "relation_schema_version": RELATION_SCHEMA_VERSION,
            "relation_graph": _plain(relation_graph),
            "relation_changes": _plain(relation_changes),
            "graph_hash": graph_hash,
            "previous_graph_hash": previous_graph_hash,
            "snapshot_sha256": snapshot_sha256,
            "market_as_of": str(
                (_value(candidate, "market") or {}).get("as_of")
                or ""
            ),
            "knowledge_cutoff": str(
                _value(candidate, "knowledge_cutoff") or ""
            ),
            "run_id": str(
                _value(context, "run_id")
                or _value(candidate, "run_id")
                or ""
            ),
        },
    }
    event_ok = None
    event_error = ""
    if event_writer is not None:
        try:
            result = event_writer(event_payload)
            event_ok = bool(
                result is None
                or result is True
                or (
                    isinstance(result, dict)
                    and result.get("ok", True)
                )
            )
            if not event_ok:
                event_error = "event_writer_rejected"
        except Exception as exc:
            event_ok = False
            event_error = type(exc).__name__

    return {
        "ok": event_ok is not False,
        "published": True,
        "duplicate": False,
        "revision": next_revision,
        "path": str(canonical),
        "context_hash": context_hash,
        "wechat_brief": build_wechat_brief(
            candidate,
            next_revision,
        ),
        "event_ok": event_ok,
        "event_error": event_error,
        "archive_path": str(archive_path or ""),
        "graph_hash": graph_hash,
        "previous_graph_hash": previous_graph_hash,
        "relation_changes": relation_changes,
    }


__all__ = [
    "build_wechat_brief",
    "publish_leader_ladder",
    "validate_leader_ladder",
]
