from __future__ import annotations

import json
import os
import re
from datetime import datetime
from pathlib import Path

from harness.contracts import stable_hash

from .leader_sandbox import TRADE_LANGUAGE_RE, _parse_date


VALID_CODE_RE = re.compile(r"^\d{6}$")


def _timestamp():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _safe_name(value):
    value = re.sub(
        r"[^A-Za-z0-9._-]+",
        "_",
        str(value or "strategy"),
    )
    return value[:100] or "strategy"


def _float(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _workspace(snapshot):
    if (
        isinstance(snapshot, dict)
        and isinstance(snapshot.get("workspace"), dict)
    ):
        return snapshot["workspace"]
    return snapshot if isinstance(snapshot, dict) else {}


def _event_time(event):
    return str(
        event.get("occurred_at")
        or event.get("event_at")
        or ""
    )


def _state_label(value):
    return str(value or "").strip()


def _valid_signal(signal):
    if not isinstance(signal, dict):
        return False
    if (
        str(signal.get("direction") or "").strip()
        or str(signal.get("time") or "").strip()
    ):
        return True
    score = _float(signal.get("score"))
    price = _float(signal.get("price"))
    return (
        score is not None and score != 0
    ) or (
        price is not None and price != 0
    )


def _string_values(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            if str(key) in {
                "input_snapshot",
                "input_snapshot_path",
            }:
                continue
            yield from _string_values(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _string_values(item)


class StrategySandboxStore:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.candidates = self.root / "candidates"
        self.verifications = self.root / "verifications"
        self.diffs = self.root / "diffs"
        self.snapshots = self.root / "snapshots"
        self.candidates.mkdir(parents=True, exist_ok=True)
        self.verifications.mkdir(parents=True, exist_ok=True)
        self.diffs.mkdir(parents=True, exist_ok=True)
        self.snapshots.mkdir(parents=True, exist_ok=True)

    def _write(self, directory, run_id, payload):
        path = directory / (_safe_name(run_id) + ".json")
        temp = path.with_suffix(".json.tmp")
        temp.write_text(
            json.dumps(
                payload,
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
        os.replace(temp, path)
        return path

    def save_candidate(self, run_id, payload):
        return self._write(self.candidates, run_id, payload)

    def save_verification(self, run_id, payload):
        return self._write(self.verifications, run_id, payload)

    def save_diff(self, run_id, payload):
        return self._write(self.diffs, run_id, payload)

    def save_snapshot(self, run_id, payload):
        return self._write(self.snapshots, run_id, payload)


def _etf_candidate(item):
    points = [
        point for point in (item.get("points") or [])
        if isinstance(point, dict)
    ]
    prices = [
        value for value in (
            _float(point.get("price")) for point in points
        )
        if value is not None
    ]
    first = _float(item.get("first"))
    last = _float(item.get("last"))
    high = _float(item.get("high"))
    low = _float(item.get("low"))
    if first is None and prices:
        first = prices[0]
    if last is None and prices:
        last = prices[-1]
    if high is None and prices:
        high = max(prices)
    if low is None and prices:
        low = min(prices)
    vwap = None
    if points:
        volume = _float(points[-1].get("volume"))
        amount = _float(points[-1].get("amount"))
        if volume and amount is not None:
            vwap = amount / volume
    range_pct = (
        (high - low) / first * 100.0
        if first and high is not None and low is not None
        else None
    )
    close_position = (
        (last - low) / (high - low)
        if (
            last is not None
            and high is not None
            and low is not None
            and high > low
        )
        else None
    )
    price_vs_vwap_pct = (
        (last / vwap - 1.0) * 100.0
        if last is not None and vwap
        else None
    )
    signals = [
        signal for signal in (item.get("signals") or [])
        if _valid_signal(signal)
    ]
    last_signal = dict(signals[-1]) if signals else {}
    position = (
        item.get("position")
        if isinstance(item.get("position"), dict)
        else {}
    )
    position_status = (
        str(position.get("status") or "").strip()
        or "unknown"
    )
    has_position_snapshot = bool(position) and (
        _int(position.get("shares")) is not None
        or _int(position.get("available_shares")) is not None
        or position_status in {"holding", "closed"}
    )
    change_pct = _float(item.get("changePct"))
    risk_flags = []
    if last is None:
        risk_flags.append("no_quote")
    if len(points) < 10:
        risk_flags.append("insufficient_points")
    if range_pct is None or range_pct <= 0:
        risk_flags.append("zero_range")
    if not signals:
        risk_flags.append("no_signal")
    if not has_position_snapshot:
        risk_flags.append("no_position_snapshot")
    score = (
        abs(change_pct or 0.0)
        + (range_pct or 0.0) * 0.2
        + (close_position or 0.0) * 2.0
    )
    priority = (
        "high"
        if score >= 6
        else "medium"
        if score >= 3
        else "low"
    )
    code = str(item.get("code") or "").strip()
    return {
        "code": code,
        "name": str(item.get("name") or code),
        "stage": "observation",
        "scenario": "observation_only",
        "priority": priority,
        "priority_score": round(score, 4),
        "features": {
            "point_count": len(points),
            "first": first,
            "last": last,
            "high": high,
            "low": low,
            "change_pct": change_pct,
            "range_pct": (
                round(range_pct, 4)
                if range_pct is not None
                else None
            ),
            "close_position": (
                round(close_position, 4)
                if close_position is not None
                else None
            ),
            "vwap": round(vwap, 6) if vwap is not None else None,
            "price_vs_vwap_pct": (
                round(price_vs_vwap_pct, 4)
                if price_vs_vwap_pct is not None
                else None
            ),
            "signal_count": len(signals),
        },
        "last_signal": last_signal,
        "position_status": position_status,
        "holding_snapshot": (
            position_status == "holding"
            and _int(position.get("shares")) is not None
            and _int(position.get("available_shares")) is not None
        ),
        "position": {
            "status": str(position.get("status") or ""),
            "shares": _int(position.get("shares")),
            "available_shares": _int(
                position.get("available_shares")
            ),
            "avg_cost": _float(position.get("avg_cost")),
        } if position else {},
        "risk_flags": sorted(set(risk_flags)),
        "validation_focus": [
            "次日是否站稳当日VWAP",
            "信号出现后价格是否延续",
            "持仓可卖数量与T+1约束",
        ],
        "invalidation_conditions": [
            "行情快照缺失或时间倒退",
            "信号与价格方向背离",
            "数据时间晚于知识截止时间",
        ],
        "evidence_refs": ["workspace:etf:" + code] if code else [],
    }


def build_etf_strategy_candidate(snapshot):
    workspace = _workspace(snapshot)
    items = [
        item
        for item in (
            ((workspace.get("etfs") or {}).get("items") or [])
        )
        if isinstance(item, dict)
    ]
    candidates = [
        candidate
        for candidate in (_etf_candidate(item) for item in items)
        if candidate["code"]
    ]
    missing_fields = []
    if not items:
        missing_fields.append("etf_items")
    if any(
        "insufficient_points" in item["risk_flags"]
        for item in candidates
    ):
        missing_fields.append("etf_intraday_points")
    if any(
        not item["position"]
        for item in candidates
    ):
        missing_fields.append("etf_position")
    missing_fields.extend([
        "out_of_sample_outcomes",
        "full_day_events",
    ])
    evidence_refs = sorted({
        ref
        for item in candidates
        for ref in item["evidence_refs"]
        if ref
    })
    input_snapshot = {
        "tradeDate": str(workspace.get("tradeDate") or ""),
        "etfs": {
            "items": [dict(item) for item in items],
        },
    }
    return {
        "schema_version": 1,
        "asset_class": "etf",
        "snapshot_id": "etf_" + stable_hash(input_snapshot)[:16],
        "trade_date": str(workspace.get("tradeDate") or ""),
        "as_of": _timestamp(),
        "builder_version": "strategy_agents_v3",
        "input_snapshot": input_snapshot,
        "input_snapshot_hash": stable_hash(input_snapshot),
        "candidates": candidates,
        "evidence_refs": evidence_refs,
        "missing_fields": sorted(set(missing_fields)),
        "observation_count": sum(
            1
            for item in candidates
            if item["position_status"] == "holding"
            and item["holding_snapshot"]
        ),
        "events_scope": "workspace_window",
        "performance_claim": False,
        "production_strategy_changed": False,
        "candidate_only": True,
        "observe_only": True,
        "not_a_trade_instruction": True,
        "generated_at": _timestamp(),
    }


def _stock_records(workspace):
    stocks = workspace.get("stocks") or {}
    positions = [
        item for item in (stocks.get("positions") or [])
        if isinstance(item, dict)
    ]
    candidates = [
        item for item in (stocks.get("candidates") or [])
        if isinstance(item, dict)
    ]
    events = [
        item for item in (stocks.get("events") or [])
        if isinstance(item, dict)
    ]
    merged = {}

    def add(item, source):
        code = str(item.get("code") or "").strip()
        if not code:
            return
        record = merged.setdefault(code, {
            "code": code,
            "name": str(item.get("name") or code),
            "sources": [],
            "position": {},
            "candidate": {},
        })
        if item.get("name"):
            record["name"] = str(item.get("name"))
        if source not in record["sources"]:
            record["sources"].append(source)
        if source == "position":
            record["position"] = {
                "shares": _int(item.get("shares")),
                "available_shares": _int(
                    item.get("available_shares")
                ),
                "avg_cost": _float(item.get("avg_cost")),
                "market_price": _float(item.get("market_price")),
                "quote_as_of": str(item.get("quote_as_of") or ""),
                "risk_group": str(item.get("risk_group") or ""),
            }
        else:
            record["candidate"] = {
                "score": _float(item.get("score")),
                "reason": str(
                    item.get("reason")
                    or item.get("note")
                    or ""
                ),
                "market_price": _float(
                    item.get("market_price")
                    or item.get("price")
                ),
            }

    for item in positions:
        add(item, "position")
    for item in candidates:
        add(item, "candidate")
    return stocks, list(merged.values()), events


def build_stock_strategy_candidate(snapshot):
    workspace = _workspace(snapshot)
    stocks, records, events = _stock_records(workspace)
    positions = [
        item for item in (stocks.get("positions") or [])
        if isinstance(item, dict)
    ]
    stock_candidates = [
        item for item in (stocks.get("candidates") or [])
        if isinstance(item, dict)
    ]
    events_by_code = {}
    for event in events:
        code = str(event.get("code") or "").strip()
        if code:
            events_by_code.setdefault(code, []).append(event)
    candidates = []
    for record in records:
        code = record["code"]
        position = record["position"]
        candidate = record["candidate"]
        code_events = sorted(
            events_by_code.get(code, []),
            key=_event_time,
        )
        latest_event = (
            dict(code_events[-1]) if code_events else {}
        )
        state_to = _state_label(latest_event.get("state_to"))
        market_price = (
            position.get("market_price")
            if position.get("market_price") is not None
            else candidate.get("market_price")
        )
        risk_flags = []
        if state_to == "止损":
            risk_flags.append("event_state_stop")
        if market_price is None:
            risk_flags.append("no_quote")
        if not latest_event:
            risk_flags.append("no_event")
        if "hard_stop" in str(position.get("risk_group") or ""):
            risk_flags.append("hard_stop")
        if "position" in record["sources"] and (
            position.get("shares") is None
        ):
            risk_flags.append("quantity_unknown")
        if "position" in record["sources"] and (
            position.get("avg_cost") is None
        ):
            risk_flags.append("cost_unknown")
        event_priority = str(
            latest_event.get("priority") or ""
        )
        if event_priority in {"P0", "P1"} or "hard_stop" in risk_flags:
            priority = "high"
        elif event_priority == "P2" or "position" in record["sources"]:
            priority = "medium"
        else:
            priority = "low"
        evidence_refs = ["workspace:stock:" + code]
        if latest_event:
            evidence_refs.append(
                "event:{}:{}".format(
                    code,
                    _event_time(latest_event),
                )
            )
        candidates.append({
            "code": code,
            "name": record["name"],
            "sources": list(record["sources"]),
            "stage": "observation",
            "scenario": "observation_only",
            "priority": priority,
            "position": position or {},
            "candidate": candidate or {},
            "latest_event": {
                "occurred_at": _event_time(latest_event),
                "event_type": str(
                    latest_event.get("event_type") or ""
                ),
                **(
                    {
                        "event_state": "stop",
                        "event_state_source": "state_to",
                    }
                    if state_to == "止损"
                    else {}
                ),
                "priority": event_priority,
                "decision_status": str(
                    latest_event.get("decision_status") or ""
                ),
            } if latest_event else {},
            "features": {
                "shares": position.get("shares"),
                "available_shares": position.get(
                    "available_shares"
                ),
                "avg_cost": position.get("avg_cost"),
                "market_price": market_price,
                "quote_as_of": position.get("quote_as_of"),
                "event_count": len(code_events),
                "sentiment_score": _float(
                    (stocks.get("sentiment") or {}).get("score")
                ),
            },
            "risk_flags": sorted(set(risk_flags)),
            "validation_focus": [
                "次日行情是否验证事件方向",
                "持仓可卖数量与T+1约束",
                "事件是否被后续数据推翻",
            ],
            "invalidation_conditions": [
                "行情或事件快照缺失",
                "价格走势与事件方向相反",
                "数据时间晚于知识截止时间",
            ],
            "evidence_refs": evidence_refs,
        })
    missing_fields = []
    if not records:
        missing_fields.append("stock_items")
    if not events:
        missing_fields.append("stock_events")
    if any(
        "no_quote" in item["risk_flags"]
        for item in candidates
    ):
        missing_fields.append("stock_quotes")
    missing_fields.extend([
        "out_of_sample_outcomes",
        "full_day_events",
    ])
    evidence_refs = sorted({
        ref
        for item in candidates
        for ref in item["evidence_refs"]
        if ref
    })
    input_snapshot = {
        "tradeDate": str(workspace.get("tradeDate") or ""),
        "stocks": {
            "positions": [dict(item) for item in positions],
            "candidates": [
                dict(item) for item in stock_candidates
            ],
            "events": [dict(item) for item in events],
            "sentiment": dict(stocks.get("sentiment") or {}),
        },
    }
    return {
        "schema_version": 1,
        "asset_class": "stock",
        "snapshot_id": "stock_" + stable_hash(input_snapshot)[:16],
        "trade_date": str(workspace.get("tradeDate") or ""),
        "as_of": _timestamp(),
        "builder_version": "strategy_agents_v3",
        "input_snapshot": input_snapshot,
        "input_snapshot_hash": stable_hash(input_snapshot),
        "candidates": candidates,
        "evidence_refs": evidence_refs,
        "missing_fields": sorted(set(missing_fields)),
        "observation_count": sum(
            1
            for item in candidates
            if "position" in item["sources"]
            and _int(item["position"].get("shares")) is not None
        ),
        "events_scope": "workspace_window",
        "performance_claim": False,
        "production_strategy_changed": False,
        "candidate_only": True,
        "observe_only": True,
        "not_a_trade_instruction": True,
        "generated_at": _timestamp(),
    }


def build_strategy_verification_report(
    candidate,
    candidate_artifact_id,
    asset_class,
):
    candidate = candidate if isinstance(candidate, dict) else {}
    checks = []
    failures = []
    warnings = []
    counterexamples = []
    expected_asset = str(asset_class or "").strip().lower()
    if candidate.get("evidence_refs"):
        checks.append("evidence_refs")
    else:
        failures.append("missing_evidence_refs")
    if candidate.get("candidate_only") is True:
        checks.append("candidate_only")
    else:
        failures.append("candidate_only_required")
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
        for field in candidate.get("missing_fields") or []:
            warnings.append("missing_field:" + str(field))
    else:
        failures.append("missing_fields_required")
    if str(candidate.get("asset_class") or "") == expected_asset:
        checks.append("asset_class")
    else:
        failures.append("asset_class_mismatch")
    if str(candidate.get("trade_date") or "").strip():
        checks.append("trade_date")
    else:
        failures.append("trade_date_missing")
    items = [
        item for item in (candidate.get("candidates") or [])
        if isinstance(item, dict)
    ]
    if not items:
        failures.append("no_candidates")
        warnings.append("no_candidates")
    codes = [
        str(item.get("code") or "").strip()
        for item in items
    ]
    duplicates = sorted({
        code for code in codes if code and codes.count(code) > 1
    })
    if duplicates:
        for code in duplicates:
            failures.append("duplicate_code:" + code)
        counterexamples.append("候选存在重复代码")
    else:
        checks.append("unique_codes")
    invalid = sorted({
        code or "<empty>"
        for code in codes
        if not VALID_CODE_RE.fullmatch(code)
    })
    if invalid:
        for code in invalid:
            failures.append("invalid_code:" + code)
        counterexamples.append("候选存在非法股票代码")
    else:
        checks.append("valid_codes")
    observation_ok = True
    risk_ok = True
    focus_ok = True
    invalidation_ok = True
    for item in items:
        code = str(item.get("code") or "").strip()
        if (
            str(item.get("stage") or "") != "observation"
            or str(item.get("scenario") or "")
            != "observation_only"
        ):
            observation_ok = False
            failures.append("observation_stage_required:" + code)
        if not isinstance(item.get("risk_flags"), list):
            risk_ok = False
            failures.append("risk_flags_missing:" + code)
        if not item.get("validation_focus"):
            focus_ok = False
            failures.append("validation_focus_missing:" + code)
        if not item.get("invalidation_conditions"):
            invalidation_ok = False
            failures.append(
                "invalidation_conditions_missing:" + code
            )
    if observation_ok:
        checks.append("observation_stage")
    if risk_ok:
        checks.append("risk_flags_present")
    if focus_ok:
        checks.append("validation_focus_present")
    if invalidation_ok:
        checks.append("invalidation_conditions_present")
    trade_values = [
        value for value in _string_values(candidate)
        if TRADE_LANGUAGE_RE.search(value)
    ]
    if trade_values:
        failures.append("trade_language_detected")
        counterexamples.append("候选包含交易指令语言")
    else:
        checks.append("no_trade_language")
    trade_date = _parse_date(candidate.get("trade_date"))
    if expected_asset == "stock":
        for item in items:
            code = str(item.get("code") or "").strip()
            if "workspace:stock:" + code not in (
                item.get("evidence_refs") or []
            ):
                failures.append("source_evidence_mismatch:" + code)
            event = (
                item.get("latest_event")
                if isinstance(item.get("latest_event"), dict)
                else {}
            )
            if (
                str(event.get("event_state") or "") == "stop"
                and str(event.get("event_state_source") or "")
                != "state_to"
            ):
                failures.append("event_state_source_missing:" + code)
            if event:
                event_date = _parse_date(event.get("occurred_at"))
                if event_date is None:
                    failures.append("event_time_missing:" + code)
                elif trade_date is not None and event_date > trade_date:
                    failures.append("future_event:" + code)
            position = (
                item.get("position")
                if isinstance(item.get("position"), dict)
                else {}
            )
            if "position" not in (item.get("sources") or []):
                continue
            shares = position.get("shares")
            available = position.get("available_shares")
            if shares is None or available is None:
                failures.append("position_quantity_missing:" + code)
                continue
            if (
                isinstance(shares, (int, float))
                and shares < 0
            ):
                failures.append("negative_shares:" + code)
            if (
                isinstance(available, (int, float))
                and available < 0
            ):
                failures.append("negative_available_shares:" + code)
            if (
                isinstance(shares, (int, float))
                and isinstance(available, (int, float))
                and available > shares
            ):
                failures.append("available_gt_shares:" + code)
    else:
        for item in items:
            code = str(item.get("code") or "").strip()
            if "workspace:etf:" + code not in (
                item.get("evidence_refs") or []
            ):
                failures.append("source_evidence_mismatch:" + code)
            if str(item.get("position_status") or "") == "holding":
                position = (
                    item.get("position")
                    if isinstance(item.get("position"), dict)
                    else {}
                )
                shares = position.get("shares")
                available = position.get("available_shares")
                if shares is None or available is None:
                    failures.append("position_quantity_missing:" + code)
                elif available > shares:
                    failures.append("available_gt_shares:" + code)
            if "insufficient_points" in (
                item.get("risk_flags") or []
            ):
                warnings.append("insufficient_points:" + code)
    if any(
        str(field).startswith("out_of_sample")
        for field in candidate.get("missing_fields") or []
    ):
        checks.append("out_of_sample_gap_reported")
    return {
        "candidate_artifact_id": str(candidate_artifact_id),
        "asset_class": expected_asset,
        "verdict": "pass" if not failures else "fail",
        "checks": list(dict.fromkeys(checks)),
        "warnings": list(dict.fromkeys(warnings)),
        "counterexamples": list(dict.fromkeys(counterexamples)),
        "failures": list(dict.fromkeys(failures)),
        "verified_at": _timestamp(),
    }


def _normalized_strategy_item(item, asset_class):
    item = item if isinstance(item, dict) else {}
    position = (
        item.get("position")
        if isinstance(item.get("position"), dict)
        else {}
    )
    features = (
        item.get("features")
        if isinstance(item.get("features"), dict)
        else {}
    )
    result = {
        "code": str(item.get("code") or ""),
        "name": str(item.get("name") or ""),
        "stage": str(item.get("stage") or ""),
        "scenario": str(item.get("scenario") or ""),
        "priority": str(item.get("priority") or ""),
        "position_status": str(
            item.get("position_status") or ""
        ),
        "holding_snapshot": bool(item.get("holding_snapshot")),
        "position": {
            "shares": position.get("shares"),
            "available_shares": position.get("available_shares"),
            "avg_cost": position.get("avg_cost"),
            "market_price": position.get("market_price"),
        },
        "risk_flags": sorted(
            str(value) for value in (item.get("risk_flags") or [])
        ),
        "validation_focus": [
            str(value)
            for value in (item.get("validation_focus") or [])
        ],
        "invalidation_conditions": [
            str(value)
            for value in (
                item.get("invalidation_conditions") or []
            )
        ],
    }
    if asset_class == "etf":
        signal = (
            item.get("last_signal")
            if isinstance(item.get("last_signal"), dict)
            else {}
        )
        result["last_signal"] = {
            "direction": str(signal.get("direction") or ""),
            "time": str(signal.get("time") or ""),
            "score": signal.get("score"),
            "price": signal.get("price"),
        }
        result["features"] = {
            "point_count": features.get("point_count"),
            "first": features.get("first"),
            "last": features.get("last"),
            "high": features.get("high"),
            "low": features.get("low"),
            "change_pct": features.get("change_pct"),
            "range_pct": features.get("range_pct"),
            "close_position": features.get("close_position"),
            "vwap": features.get("vwap"),
            "price_vs_vwap_pct": features.get(
                "price_vs_vwap_pct"
            ),
            "signal_count": features.get("signal_count"),
        }
    else:
        event = (
            item.get("latest_event")
            if isinstance(item.get("latest_event"), dict)
            else {}
        )
        result["latest_event"] = {
            "occurred_at": str(event.get("occurred_at") or ""),
            "event_type": str(event.get("event_type") or ""),
            "priority": str(event.get("priority") or ""),
            "decision_status": str(
                event.get("decision_status") or ""
            ),
            "event_state": str(event.get("event_state") or ""),
            "event_state_source": str(
                event.get("event_state_source") or ""
            ),
        }
        result["features"] = {
            "shares": features.get("shares"),
            "available_shares": features.get(
                "available_shares"
            ),
            "avg_cost": features.get("avg_cost"),
            "market_price": features.get("market_price"),
            "quote_as_of": features.get("quote_as_of"),
            "event_count": features.get("event_count"),
            "sentiment_score": features.get("sentiment_score"),
        }
    return result


def _normalized_strategy_document(candidate):
    candidate = candidate if isinstance(candidate, dict) else {}
    asset_class = str(candidate.get("asset_class") or "")
    items = [
        item for item in (candidate.get("candidates") or [])
        if isinstance(item, dict)
    ]
    return {
        "asset_class": asset_class,
        "trade_date": str(candidate.get("trade_date") or ""),
        "snapshot_id": str(candidate.get("snapshot_id") or ""),
        "input_snapshot_hash": str(
            candidate.get("input_snapshot_hash") or ""
        ),
        "builder_version": str(
            candidate.get("builder_version") or ""
        ),
        "observation_count": candidate.get("observation_count"),
        "missing_fields": sorted(
            str(value)
            for value in (candidate.get("missing_fields") or [])
        ),
        "candidates": sorted(
            (
                _normalized_strategy_item(item, asset_class)
                for item in items
            ),
            key=lambda item: item["code"],
        ),
    }


def _field_differences(left, right, prefix=""):
    if type(left) is not type(right):
        return [prefix or "value"]
    if isinstance(left, dict):
        result = []
        for key in sorted(set(left) | set(right)):
            path = f"{prefix}.{key}" if prefix else str(key)
            if key not in left or key not in right:
                result.append(path)
            else:
                result.extend(
                    _field_differences(left[key], right[key], path)
                )
        return result
    if isinstance(left, list):
        return [] if left == right else [prefix or "value"]
    return [] if left == right else [prefix or "value"]


def compare_strategy_candidates(
    source,
    replayed,
    source_verification=None,
    replay_verification=None,
    require_same_input=True,
):
    source = source if isinstance(source, dict) else {}
    replayed = replayed if isinstance(replayed, dict) else {}
    incomparable = []
    if not isinstance(source.get("candidates"), list):
        incomparable.append("source_missing_candidates")
    if not isinstance(replayed.get("candidates"), list):
        incomparable.append("replay_missing_candidates")
    if str(source.get("asset_class") or "") not in {
        "etf",
        "stock",
    }:
        incomparable.append("source_asset_class_invalid")
    if str(replayed.get("asset_class") or "") != str(
        source.get("asset_class") or ""
    ):
        incomparable.append("asset_class_mismatch")
    if not str(source.get("trade_date") or "").strip() or not str(
        replayed.get("trade_date") or ""
    ).strip():
        incomparable.append("missing_trade_date")
    if require_same_input:
        source_hash = str(
            source.get("input_snapshot_hash") or ""
        )
        replay_hash = str(
            replayed.get("input_snapshot_hash") or ""
        )
        if not source_hash or not replay_hash:
            incomparable.append("missing_input_snapshot_hash")
        elif source_hash != replay_hash:
            incomparable.append("input_snapshot_mismatch")
    source_doc = _normalized_strategy_document(source)
    replay_doc = _normalized_strategy_document(replayed)
    source_items = {
        item["code"]: item
        for item in source_doc["candidates"]
    }
    replay_items = {
        item["code"]: item
        for item in replay_doc["candidates"]
    }
    added = sorted(set(replay_items) - set(source_items))
    removed = sorted(set(source_items) - set(replay_items))
    changed = []
    unchanged = []
    for code in sorted(set(source_items) & set(replay_items)):
        fields = _field_differences(
            source_items[code],
            replay_items[code],
        )
        if fields:
            changed.append({"code": code, "fields": fields})
        else:
            unchanged.append(code)
    reasons = []
    if added or removed:
        reasons.append("candidate_set_changed")
    if changed:
        reasons.append("candidate_fields_changed")
    all_fields = {
        field
        for item in changed
        for field in item["fields"]
    }
    for prefix, reason in (
        ("priority", "priority_changed"),
        ("position", "position_changed"),
        ("risk_flags", "risk_flags_changed"),
        ("last_signal", "signal_changed"),
        ("latest_event", "event_changed"),
        ("features", "features_changed"),
        ("position_status", "position_status_changed"),
    ):
        if any(
            field == prefix or field.startswith(prefix + ".")
            for field in all_fields
        ):
            reasons.append(reason)
    if source_verification or replay_verification:
        source_verification = (
            source_verification
            if isinstance(source_verification, dict)
            else {}
        )
        replay_verification = (
            replay_verification
            if isinstance(replay_verification, dict)
            else {}
        )
        source_verdict = str(
            source_verification.get("verdict") or ""
        )
        replay_verdict = str(
            replay_verification.get("verdict") or ""
        )
        source_failures = sorted(
            source_verification.get("failures") or []
        )
        replay_failures = sorted(
            replay_verification.get("failures") or []
        )
        if (source_verdict, source_failures) != (
            replay_verdict,
            replay_failures,
        ):
            reasons.append("verification_changed")
    status = (
        "incomparable"
        if incomparable
        else "match"
        if not reasons
        else "different"
    )
    return {
        "status": status,
        "source_hash": stable_hash(source_doc),
        "replay_hash": stable_hash(replay_doc),
        "source_snapshot_id": source_doc["snapshot_id"],
        "replay_snapshot_id": replay_doc["snapshot_id"],
        "source_input_hash": source_doc["input_snapshot_hash"],
        "replay_input_hash": replay_doc["input_snapshot_hash"],
        "added_codes": added,
        "removed_codes": removed,
        "changed": changed,
        "unchanged_codes": unchanged,
        "reasons": sorted(set(reasons)),
        "incomparable_reasons": sorted(set(incomparable)),
        "generated_at": _timestamp(),
    }


def diff_strategy_candidates(
    source,
    replayed,
    source_verification=None,
    replay_verification=None,
):
    return compare_strategy_candidates(
        source,
        replayed,
        source_verification=source_verification,
        replay_verification=replay_verification,
        require_same_input=False,
    )


class StrategyReplayService:
    def __init__(self, sandbox_root=None):
        self.store = StrategySandboxStore(
            sandbox_root or "strategy_sandbox"
        )

    def _incomparable(self, source, reason):
        source_doc = _normalized_strategy_document(source)
        return {
            "status": "incomparable",
            "source_hash": stable_hash(source_doc),
            "replay_hash": "",
            "source_snapshot_id": source_doc["snapshot_id"],
            "replay_snapshot_id": "",
            "source_input_hash": source_doc[
                "input_snapshot_hash"
            ],
            "replay_input_hash": "",
            "added_codes": [],
            "removed_codes": [],
            "changed": [],
            "unchanged_codes": [],
            "reasons": [],
            "incomparable_reasons": [reason],
            "generated_at": _timestamp(),
        }

    def replay(self, source_candidate, run_id="replay"):
        source = (
            source_candidate
            if isinstance(source_candidate, dict)
            else {}
        )
        asset_class = str(source.get("asset_class") or "")
        input_snapshot = source.get("input_snapshot")
        if not isinstance(input_snapshot, dict) or not input_snapshot:
            snapshot_path = str(
                source.get("input_snapshot_path") or ""
            ).strip()
            if snapshot_path:
                try:
                    input_snapshot = json.loads(
                        Path(snapshot_path).read_text(
                            encoding="utf-8"
                        )
                    )
                except Exception:
                    input_snapshot = None
        if (
            not isinstance(input_snapshot, dict)
            or not input_snapshot
        ):
            report = self._incomparable(
                source,
                "missing_input_snapshot",
            )
        elif asset_class not in {"etf", "stock"}:
            report = self._incomparable(
                source,
                "unsupported_asset_class",
            )
        else:
            builder = (
                build_etf_strategy_candidate
                if asset_class == "etf"
                else build_stock_strategy_candidate
            )
            replayed = builder(input_snapshot)
            report = compare_strategy_candidates(
                source,
                replayed,
                require_same_input=True,
            )
        path = self.store.save_diff(
            run_id or "replay",
            report,
        )
        report["sandbox_path"] = str(path)
        return report


class _StrategyRuntimeBase:
    asset_class = ""
    artifact_type = "strategy_candidate"

    def __init__(self, workspace_reader=None, sandbox_root=None):
        self.workspace_reader = workspace_reader or (lambda: {})
        self.store = StrategySandboxStore(
            sandbox_root or "strategy_sandbox"
        )

    def build(self, snapshot):
        raise NotImplementedError


class EtfStrategySandboxRuntime(_StrategyRuntimeBase):
    asset_class = "etf"

    def build(self, snapshot):
        return build_etf_strategy_candidate(snapshot)

    def run(self, agent_id, contract):
        now = _timestamp()
        yield {
            "agent_id": agent_id,
            "stage": "etf_strategy_candidate",
            "current_step": "读取ETF行情与持仓并生成观察候选",
            "progress_signature": "etf:strategy:candidate",
            "heartbeat_at": now,
            "last_progress_at": now,
        }
        try:
            report = self.build(self.workspace_reader())
            if not report.get("candidates"):
                yield {
                    "agent_id": agent_id,
                    "error": {
                        "code": "etf_items_missing",
                        "message": "ETF行情项为空，无法生成观察候选",
                    },
                    "heartbeat_at": _timestamp(),
                    "last_progress_at": _timestamp(),
                }
                return
            input_snapshot = report.pop(
                "input_snapshot",
                None,
            )
            if isinstance(input_snapshot, dict) and input_snapshot:
                snapshot_path = self.store.save_snapshot(
                    contract.get("run_id"),
                    input_snapshot,
                )
                report["input_snapshot_path"] = str(
                    snapshot_path
                )
            path = self.store.save_candidate(
                contract.get("run_id"),
                report,
            )
            report["sandbox_path"] = str(path)
        except Exception as exc:
            yield {
                "agent_id": agent_id,
                "error": {
                    "code": "etf_candidate_failed",
                    "message": "ETF候选生成失败:"
                    + type(exc).__name__,
                },
                "heartbeat_at": _timestamp(),
                "last_progress_at": _timestamp(),
            }
            return
        now = _timestamp()
        yield {
            "agent_id": agent_id,
            "stage": "completed",
            "current_step": "ETF观察候选完成",
            "progress_signature": "completed",
            "heartbeat_at": now,
            "last_progress_at": now,
            "result": {
                "status": "succeeded",
                "summary": "生成{}个ETF观察候选".format(
                    len(report["candidates"])
                ),
                "artifact_type": "strategy_candidate",
                "artifact_content": report,
                "evidence_refs": report["evidence_refs"],
            },
        }


class StockStrategySandboxRuntime(_StrategyRuntimeBase):
    asset_class = "stock"

    def build(self, snapshot):
        return build_stock_strategy_candidate(snapshot)

    def run(self, agent_id, contract):
        now = _timestamp()
        yield {
            "agent_id": agent_id,
            "stage": "stock_strategy_candidate",
            "current_step": "读取个股持仓、事件与候选并生成观察候选",
            "progress_signature": "stock:strategy:candidate",
            "heartbeat_at": now,
            "last_progress_at": now,
        }
        try:
            report = self.build(self.workspace_reader())
            if not report.get("candidates"):
                yield {
                    "agent_id": agent_id,
                    "error": {
                        "code": "stock_items_missing",
                        "message": "个股持仓与候选为空，无法生成观察候选",
                    },
                    "heartbeat_at": _timestamp(),
                    "last_progress_at": _timestamp(),
                }
                return
            input_snapshot = report.pop(
                "input_snapshot",
                None,
            )
            if isinstance(input_snapshot, dict) and input_snapshot:
                snapshot_path = self.store.save_snapshot(
                    contract.get("run_id"),
                    input_snapshot,
                )
                report["input_snapshot_path"] = str(
                    snapshot_path
                )
            path = self.store.save_candidate(
                contract.get("run_id"),
                report,
            )
            report["sandbox_path"] = str(path)
        except Exception as exc:
            yield {
                "agent_id": agent_id,
                "error": {
                    "code": "stock_candidate_failed",
                    "message": "个股候选生成失败:"
                    + type(exc).__name__,
                },
                "heartbeat_at": _timestamp(),
                "last_progress_at": _timestamp(),
            }
            return
        now = _timestamp()
        yield {
            "agent_id": agent_id,
            "stage": "completed",
            "current_step": "个股观察候选完成",
            "progress_signature": "completed",
            "heartbeat_at": now,
            "last_progress_at": now,
            "result": {
                "status": "succeeded",
                "summary": "生成{}个个股观察候选".format(
                    len(report["candidates"])
                ),
                "artifact_type": "strategy_candidate",
                "artifact_content": report,
                "evidence_refs": report["evidence_refs"],
            },
        }


class _VerificationRuntimeBase:
    asset_class = ""
    upstream_node_id = ""
    failure_code = ""

    def __init__(self, sandbox_root=None):
        self.store = StrategySandboxStore(
            sandbox_root or "strategy_sandbox"
        )

    def run(self, agent_id, contract):
        now = _timestamp()
        yield {
            "agent_id": agent_id,
            "stage": self.asset_class + "_verification",
            "current_step": "独立验收{}观察候选边界".format(
                self.asset_class.upper()
            ),
            "progress_signature": self.asset_class + ":verify",
            "heartbeat_at": now,
            "last_progress_at": now,
        }
        upstream = contract.get("upstream") or {}
        candidate_result = (
            upstream.get(self.upstream_node_id) or {}
        )
        candidate = candidate_result.get("artifact_content") or {}
        candidate_artifact_id = (
            (candidate_result.get("artifact") or {})
            .get("artifact_id")
            or ""
        )
        report = build_strategy_verification_report(
            candidate,
            candidate_artifact_id,
            self.asset_class,
        )
        path = self.store.save_verification(
            contract.get("run_id"),
            report,
        )
        report["sandbox_path"] = str(path)
        if report["verdict"] != "pass":
            yield {
                "agent_id": agent_id,
                "error": {
                    "code": self.failure_code,
                    "message": "{}候选验收未通过：{}".format(
                        self.asset_class.upper(),
                        "、".join(report["failures"][:4]),
                    ),
                },
                "heartbeat_at": _timestamp(),
                "last_progress_at": _timestamp(),
            }
            return
        now = _timestamp()
        yield {
            "agent_id": agent_id,
            "stage": "completed",
            "current_step": "{}候选验收完成".format(
                self.asset_class.upper()
            ),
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


class EtfVerificationSandboxRuntime(_VerificationRuntimeBase):
    asset_class = "etf"
    upstream_node_id = "etf_candidate"
    failure_code = "etf_verification_failed"


class StockVerificationSandboxRuntime(_VerificationRuntimeBase):
    asset_class = "stock"
    upstream_node_id = "stock_candidate"
    failure_code = "stock_verification_failed"


__all__ = [
    "EtfStrategySandboxRuntime",
    "EtfVerificationSandboxRuntime",
    "StockStrategySandboxRuntime",
    "StockVerificationSandboxRuntime",
    "StrategySandboxStore",
    "StrategyReplayService",
    "build_etf_strategy_candidate",
    "build_stock_strategy_candidate",
    "build_strategy_verification_report",
    "compare_strategy_candidates",
    "diff_strategy_candidates",
]
