from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote


CHINA_TZ = timezone(timedelta(hours=8))
CODE_RE = re.compile(r"(?<!\d)(\d{6})(?!\d)")
BOARD_TAGS = {
    "one_board": "ladder_1",
    "two_board": "ladder_2",
    "three_board": "ladder_3",
    "four_board": "ladder_4",
    "five_board": "ladder_5",
    "six_board": "ladder_6",
    "seven_board": "ladder_7",
    "eight_board": "ladder_8",
    "nine_board": "ladder_9",
}
BRANCH_ROLE_TAGS = {
    "leaders": "branch_leader",
    "capacity_anchor": "capacity_anchor",
    "representatives": "branch_representative",
    "negative_followers": "negative_follower",
}


def _parse_time(value, end_of_day=False):
    text = str(value or "").strip()
    if not text:
        return None
    normalized = text.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        try:
            parsed = datetime.strptime(text[:10], "%Y-%m-%d")
        except ValueError:
            return None
        if "close" in text.lower():
            parsed = parsed.replace(hour=15, minute=0, second=0)
        elif end_of_day:
            parsed = parsed.replace(hour=23, minute=59, second=59)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=CHINA_TZ)
    return parsed.astimezone(CHINA_TZ)


def _codes(value):
    if value in (None, ""):
        return []
    values = value if isinstance(value, (list, tuple, set)) else [value]
    result = []
    for item in values:
        result.extend(CODE_RE.findall(str(item or "")))
    return sorted(set(result))


def _as_float(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _average(values):
    numbers = [value for value in values if value is not None]
    if not numbers:
        return None
    return round(sum(numbers) / len(numbers), 4)


class LeaderResearchContextService:
    def __init__(self, research_db, reports_dir, now_provider=None):
        self.research_db = Path(research_db)
        self.reports_dir = Path(reports_dir)
        self.now_provider = now_provider or (
            lambda: datetime.now().astimezone()
        )

    def latest_ladder(self, knowledge_cutoff=None):
        cutoff = _parse_time(knowledge_cutoff)
        if cutoff is None:
            cutoff = _parse_time(self.now_provider())
        candidates = []
        for path in self.reports_dir.glob("*_hot_sector_ladder.json"):
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            trade_date = _parse_time(
                payload.get("trade_date")
                or payload.get("as_of")
                or path.name[:10],
                end_of_day=True,
            )
            if trade_date is None or trade_date.date() > cutoff.date():
                continue
            as_of = _parse_time(
                payload.get("as_of")
                or payload.get("trade_date"),
                end_of_day=True,
            )
            if as_of is not None and as_of > cutoff:
                continue
            candidates.append((trade_date, path.name, payload))
        if not candidates:
            return {}
        candidates.sort(key=lambda item: (item[0], item[1]))
        payload = dict(candidates[-1][2])
        payload["_source_file"] = candidates[-1][1]
        return payload

    def build(self, codes, knowledge_cutoff):
        normalized_codes = tuple(
            sorted({
                str(code).zfill(6)
                for code in (codes or ())
                if str(code or "").strip()
            })
        )
        cutoff = _parse_time(knowledge_cutoff)
        if cutoff is None:
            cutoff = _parse_time(self.now_provider())
        ladder = self.latest_ladder(cutoff)
        histories = self._code_histories(normalized_codes, cutoff)
        stock_context = {
            code: {
                "tags": self._ladder_tags(ladder, code),
                "branches": self._ladder_branches(ladder, code),
                "history": histories.get(
                    code,
                    self._empty_history(),
                ),
            }
            for code in normalized_codes
        }
        missing = []
        if not ladder:
            missing.append("live_ladder")
        if any(
            not item["history"].get("settled_count")
            for item in stock_context.values()
        ):
            missing.append("code_history")
        return {
            "ladder": self._ladder_summary(ladder, cutoff),
            "stocks": stock_context,
            "knowledge_cutoff": cutoff.isoformat(timespec="seconds"),
            "missing_fields": missing,
        }

    def _connect_read_only(self):
        if not self.research_db.is_file():
            raise FileNotFoundError(str(self.research_db))
        uri = "file:{}?mode=ro".format(
            quote(self.research_db.resolve().as_posix(), safe="/:")
        )
        connection = sqlite3.connect(uri, uri=True)
        connection.row_factory = sqlite3.Row
        return connection

    def _prediction_columns(self, connection):
        rows = connection.execute(
            "PRAGMA table_info(predictions)"
        ).fetchall()
        return {str(row["name"]) for row in rows}

    def _code_histories(self, codes, cutoff):
        if not codes:
            return {}
        connection = self._connect_read_only()
        try:
            columns = self._prediction_columns(connection)
            required = {
                "prediction_id",
                "code",
                "target_date",
                "superseded_by",
            }
            if not required.issubset(columns):
                raise ValueError("research_predictions_schema_invalid")
            placeholders = ",".join("?" for _ in codes)
            prediction_rows = connection.execute(
                """
                SELECT prediction_id, code, target_date,
                       superseded_by, created_at, stage
                FROM predictions
                WHERE code IN ({})
                  AND target_date <= ?
                  AND superseded_by IS NULL
                """.format(placeholders),
                (*codes, cutoff.date().isoformat()),
            ).fetchall()
            eligible = {}
            for row in prediction_rows:
                created_at = _parse_time(row["created_at"])
                if created_at is None or created_at > cutoff:
                    continue
                target_start = datetime.strptime(
                    str(row["target_date"]),
                    "%Y-%m-%d",
                ).replace(tzinfo=CHINA_TZ)
                if (
                    created_at >= target_start
                    or str(row["stage"] or "")
                    not in {"premarket", "auction_revision"}
                ):
                    continue
                identity = (
                    str(row["code"]).zfill(6),
                    str(row["target_date"]),
                )
                stage_rank = (
                    1
                    if str(row["stage"] or "") == "auction_revision"
                    else 0
                )
                existing = eligible.get(identity)
                if existing is not None:
                    existing_rank = (
                        1
                        if str(existing.get("stage") or "")
                        == "auction_revision"
                        else 0
                    )
                    if stage_rank < existing_rank:
                        continue
                    if (
                        stage_rank == existing_rank
                        and str(row["prediction_id"])
                        >= str(existing["prediction_id"])
                    ):
                        continue
                eligible[identity] = dict(row)
            outcome_rows = []
            if eligible:
                outcome_rows = connection.execute(
                    """
                    SELECT settlement_id, prediction_id, primary_hit,
                           open_hit, path_hit, close_hit,
                           open_to_close_pct, max_adverse_pct, settled_at
                    FROM outcomes
                    WHERE prediction_id IN ({})
                    """.format(
                        ",".join("?" for _ in eligible)
                    ),
                    tuple(
                        row["prediction_id"]
                        for row in eligible.values()
                    ),
                ).fetchall()
            retrospective_rows = connection.execute(
                """
                SELECT p.prediction_id, p.code, p.target_date,
                       p.created_at, p.stage, o.settled_at
                FROM predictions p
                LEFT JOIN outcomes o
                  ON o.prediction_id=p.prediction_id
                WHERE p.code IN ({})
                  AND p.target_date <= ?
                  AND p.superseded_by IS NULL
                  AND p.stage='retrospective_replay'
                """.format(placeholders),
                (*codes, cutoff.date().isoformat()),
            ).fetchall()
        finally:
            connection.close()

        outcomes = {}
        for row in outcome_rows:
            settled_at = _parse_time(row["settled_at"])
            if settled_at is None or settled_at > cutoff:
                continue
            outcomes[str(row["prediction_id"])] = dict(row)
        retrospective = {}
        for row in retrospective_rows:
            created_at = _parse_time(row["created_at"])
            if created_at is None or created_at > cutoff:
                continue
            code = str(row["code"]).zfill(6)
            item = retrospective.setdefault(code, {
                "prediction_count": 0,
                "settled_count": 0,
            })
            item["prediction_count"] += 1
            settled_at = _parse_time(row["settled_at"])
            if settled_at is not None and settled_at <= cutoff:
                item["settled_count"] += 1
        result = {}
        for code in codes:
            predictions = [
                row for row in eligible.values()
                if str(row["code"]).zfill(6) == code
            ]
            settled = [
                outcomes[str(row["prediction_id"])]
                for row in predictions
                if str(row["prediction_id"]) in outcomes
            ]
            target_dates = [
                str(row.get("target_date") or "")
                for row in predictions
                if row.get("target_date")
            ]
            result[code] = {
                "prediction_count": len(predictions),
                "settled_count": len(settled),
                "primary_hit_rate": _average(
                    [_as_float(row["primary_hit"]) for row in settled]
                ),
                "open_hit_rate": _average(
                    [_as_float(row["open_hit"]) for row in settled]
                ),
                "path_hit_rate": _average(
                    [_as_float(row["path_hit"]) for row in settled]
                ),
                "close_hit_rate": _average(
                    [_as_float(row["close_hit"]) for row in settled]
                ),
                "avg_open_to_close_pct": _average([
                    _as_float(row["open_to_close_pct"])
                    for row in settled
                ]),
                "worst_max_adverse_pct": (
                    min(
                        _as_float(row["max_adverse_pct"])
                        for row in settled
                        if _as_float(row["max_adverse_pct"]) is not None
                    )
                    if any(
                        _as_float(row["max_adverse_pct"]) is not None
                        for row in settled
                    )
                    else None
                ),
                "latest_target_date": (
                    max(target_dates) if target_dates else None
                ),
                "retrospective_prediction_count": (
                    retrospective.get(code, {}).get(
                        "prediction_count",
                        0,
                    )
                ),
                "retrospective_settled_count": (
                    retrospective.get(code, {}).get(
                        "settled_count",
                        0,
                    )
                ),
            }
        return result

    @staticmethod
    def _empty_history():
        return {
            "prediction_count": 0,
            "settled_count": 0,
            "primary_hit_rate": None,
            "open_hit_rate": None,
            "path_hit_rate": None,
            "close_hit_rate": None,
            "avg_open_to_close_pct": None,
            "worst_max_adverse_pct": None,
            "latest_target_date": None,
            "retrospective_prediction_count": 0,
            "retrospective_settled_count": 0,
        }

    @staticmethod
    def _ladder_tags(ladder, code):
        tags = []
        detail = ladder.get("ladder_detail") or {}
        for field, tag in BOARD_TAGS.items():
            if code in _codes(detail.get(field)):
                tags.append(tag)
        for branch in ladder.get("branches") or []:
            if not isinstance(branch, dict):
                continue
            for field, tag in BRANCH_ROLE_TAGS.items():
                if code in _codes(branch.get(field)):
                    tags.append(tag)
        if code in _codes(ladder.get("weight_anchors")):
            tags.append("weight_anchor")
        return sorted(set(tags))

    @staticmethod
    def _ladder_branches(ladder, code):
        result = []
        for branch in ladder.get("branches") or []:
            if not isinstance(branch, dict):
                continue
            members = set()
            for field in BRANCH_ROLE_TAGS:
                members.update(_codes(branch.get(field)))
            if code in members:
                result.append({
                    "branch_id": str(branch.get("branch_id") or ""),
                    "name": str(branch.get("name") or ""),
                    "strength": str(branch.get("strength") or ""),
                })
        return result

    @staticmethod
    def _ladder_summary(ladder, cutoff):
        trade_date = _parse_time(
            ladder.get("trade_date") or ladder.get("as_of"),
            end_of_day=True,
        )
        market = ladder.get("market") or {}
        return {
            "trade_date": (
                trade_date.date().isoformat() if trade_date else None
            ),
            "as_of": str(ladder.get("as_of") or ""),
            "source_file": str(ladder.get("_source_file") or ""),
            "phase": str(market.get("phase") or ""),
            "max_height": market.get("max_height"),
            "ladder": dict(market.get("ladder") or {}),
            "freshness_days": (
                (cutoff.date() - trade_date.date()).days
                if trade_date else None
            ),
            "next_day_validation": list(
                ladder.get("next_day_validation") or []
            ),
        }


__all__ = ["LeaderResearchContextService"]
