import hashlib
import json
import re
import sqlite3
from datetime import date
from pathlib import Path


_MARKET_DATA_MISSING = "leader_ladder_market_data_missing"
_SNAPSHOT_NAME_RE = re.compile(
    r"(?P<date>\d{4}-\d{2}-\d{2})_hot_sector_ladder\.json"
)
_EXPERIENCE_RE = re.compile(
    r"精华(?:篇|编)|讲点干货|干货分享|今天(?:就)?(?:讲|聊)(?:点)?干货|"
    r"教大家|本期(?:讲|分享)|这一期(?:讲|分享)|经验分享|"
    r"复盘方法|方法课|心法"
)
_REVIEW_TITLE_RE = re.compile(
    r"复盘|午评|收评|盘前|盘后|涨停|连板|竞价|题材|板块|情绪|分时"
)
_MARKET_TERMS = (
    "今天",
    "今日",
    "明天",
    "明日",
    "开盘",
    "竞价",
    "指数",
    "盘面",
    "尾盘",
    "涨停",
    "炸板",
    "跌停",
    "连板",
    "龙头",
    "板块",
    "题材",
    "情绪",
    "分歧",
    "一致",
    "晋级",
    "断板",
    "高开",
    "低开",
    "分时",
)
_NEAR_DUPLICATE_THRESHOLD = 0.92
_MIN_NORMALIZED_TRANSCRIPT_CHARS = 200
_TRANSCRIPT_NGRAM_SIZE = 6


def _normalize_batch_ids(batch_ids):
    if batch_ids is None:
        return []

    values = [batch_ids] if isinstance(batch_ids, str) else batch_ids
    normalized = set()
    for value in values:
        if value is None:
            continue
        text = str(value).strip()
        if text:
            normalized.add(text)
    return sorted(normalized)


def _string_key(value):
    return "" if value is None else str(value)


def _source_date(video):
    raw = str((video or {}).get("published_at") or "").strip()
    if not raw:
        return ""
    try:
        return date.fromisoformat(raw[:10]).isoformat()
    except ValueError:
        return ""


def _transcript_text(video):
    texts = []
    for segment in (video or {}).get("transcript_segments") or []:
        if isinstance(segment, dict):
            text = str(segment.get("text") or "").strip()
            if text:
                texts.append(text)
    return " ".join(texts)


def _normalized_transcript(video):
    text = _transcript_text(video)
    return "".join(character.lower() for character in text if character.isalnum())


def _video_text(video, max_chars=6000):
    parts = [
        str((video or {}).get("title") or ""),
        str((video or {}).get("chapter_summary") or ""),
        _transcript_text(video),
    ]
    sections = (video or {}).get("chapter_sections")
    if isinstance(sections, (dict, list)):
        try:
            parts.append(
                json.dumps(sections, ensure_ascii=False, sort_keys=True)
            )
        except (TypeError, ValueError):
            pass
    return " ".join(parts)[:max_chars]


def _content_role(video):
    title = str((video or {}).get("title") or "")
    text = _video_text(video)
    experience = bool(_EXPERIENCE_RE.search(text))
    review_title = bool(_REVIEW_TITLE_RE.search(title))
    if experience and not review_title:
        return "experience_note"
    if experience:
        return "mixed_review_and_lesson"
    market_hits = sum(1 for term in _MARKET_TERMS if term in text)
    if review_title or market_hits >= 4:
        return "daily_review"
    return "unknown"


def _ngrams(text):
    if len(text) < _TRANSCRIPT_NGRAM_SIZE:
        return set()
    return {
        text[index:index + _TRANSCRIPT_NGRAM_SIZE]
        for index in range(len(text) - _TRANSCRIPT_NGRAM_SIZE + 1)
    }


def _near_duplicate(left, right):
    left_text = left.get("_normalized_transcript") or ""
    right_text = right.get("_normalized_transcript") or ""
    if (
        len(left_text) < _MIN_NORMALIZED_TRANSCRIPT_CHARS
        or len(right_text) < _MIN_NORMALIZED_TRANSCRIPT_CHARS
    ):
        return False
    shorter = min(len(left_text), len(right_text))
    longer = max(len(left_text), len(right_text))
    if longer == 0 or float(shorter) / longer < 0.85:
        return False
    left_grams = _ngrams(left_text)
    right_grams = _ngrams(right_text)
    if not left_grams or not right_grams:
        return False
    intersection = len(left_grams & right_grams)
    similarity = intersection / len(left_grams | right_grams)
    containment = intersection / min(len(left_grams), len(right_grams))
    return (
        similarity >= _NEAR_DUPLICATE_THRESHOLD
        or containment >= 0.98
    )


def _duplicate_entry(video, kept, reason):
    return {
        "video_id": _string_key(video.get("video_id")),
        "batch_id": _string_key(video.get("_batch_id")),
        "source_date": _string_key(video.get("source_date")),
        "content_role": _string_key(video.get("content_role")),
        "duplicate_of_video_id": _string_key(kept.get("video_id")),
        "duplicate_of_batch_id": _string_key(kept.get("_batch_id")),
        "reason": reason,
    }


def _richness(video):
    return (
        int(bool(video.get("market_review_eligible"))),
        {
            "daily_review": 3,
            "mixed_review_and_lesson": 2,
            "experience_note": 1,
            "unknown": 0,
        }.get(str(video.get("content_role") or ""), 0),
        _string_key(video.get("source_date")),
        len(video.get("_normalized_transcript") or ""),
        len(video.get("transcript_segments") or []),
        _string_key(video.get("published_at")),
        _string_key(video.get("video_id")),
    )


def _load_videos(project_root, batch_ids):
    candidates = []
    duplicates = []
    seen_video_ids = {}
    seen_content_hashes = {}
    seen_transcripts = {}

    for batch_id in batch_ids:
        inbox = project_root / "research" / "inbox" / batch_id
        for video_path in sorted(
            inbox.glob("video_*.json"), key=lambda path: path.name
        ):
            try:
                payload = json.loads(video_path.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, json.JSONDecodeError):
                continue

            if not isinstance(payload, dict) or payload.get("ok") is not True:
                continue

            video_id = _string_key(payload.get("video_id"))
            item = dict(payload)
            item["_batch_id"] = batch_id
            item["_input_path"] = str(video_path.relative_to(project_root))
            source_date = _source_date(item)
            if source_date:
                item["source_date"] = source_date
            item["content_role"] = _content_role(item)
            item["market_review_eligible"] = (
                item["content_role"] in {
                    "daily_review",
                    "mixed_review_and_lesson",
                }
            )
            item["_normalized_transcript"] = _normalized_transcript(item)

            if video_id and video_id in seen_video_ids:
                duplicates.append(_duplicate_entry(
                    item,
                    seen_video_ids[video_id],
                    "duplicate_video_id",
                ))
                continue

            content_hash = _string_key(payload.get("content_sha256"))
            if content_hash and content_hash in seen_content_hashes:
                duplicates.append(_duplicate_entry(
                    item,
                    seen_content_hashes[content_hash],
                    "duplicate_content_hash",
                ))
                continue

            normalized = item["_normalized_transcript"]
            if (
                len(normalized) >= _MIN_NORMALIZED_TRANSCRIPT_CHARS
                and normalized in seen_transcripts
            ):
                duplicates.append(_duplicate_entry(
                    item,
                    seen_transcripts[normalized],
                    "duplicate_transcript",
                ))
                continue

            if video_id:
                seen_video_ids[video_id] = item
            if content_hash:
                seen_content_hashes[content_hash] = item
            if len(normalized) >= _MIN_NORMALIZED_TRANSCRIPT_CHARS:
                seen_transcripts[normalized] = item
            candidates.append(item)

    clusters = []
    for candidate in candidates:
        for cluster in clusters:
            if any(
                _near_duplicate(candidate, existing)
                for existing in cluster
            ):
                cluster.append(candidate)
                break
        else:
            clusters.append([candidate])

    videos = []
    for cluster in clusters:
        kept = max(cluster, key=_richness)
        for duplicate in cluster:
            if duplicate is kept:
                continue
            duplicates.append(_duplicate_entry(
                duplicate,
                kept,
                "near_duplicate_transcript",
            ))
        videos.append(kept)

    videos.sort(
        key=lambda video: (
            _string_key(video.get("video_id")),
            _string_key(video.get("content_sha256")),
        )
    )
    duplicates.sort(
        key=lambda item: (
            _string_key(item.get("video_id")),
            _string_key(item.get("batch_id")),
            _string_key(item.get("reason")),
        )
    )
    for video in videos:
        video.pop("_batch_id", None)
        video.pop("_input_path", None)
        video.pop("_normalized_transcript", None)
    return videos, duplicates


def _query_market_table(conn, table_name, trade_date, *, required):
    try:
        rows = conn.execute(
            f"SELECT * FROM {table_name} WHERE date=?", (trade_date,)
        ).fetchall()
    except sqlite3.OperationalError as exc:
        if "no such table" not in str(exc).lower():
            raise
        if required:
            raise ValueError(_MARKET_DATA_MISSING) from exc
        return [], True

    dictionaries = [dict(row) for row in rows]
    if required and not dictionaries:
        raise ValueError(_MARKET_DATA_MISSING)
    return dictionaries, False


def _load_market(project_root, trade_date):
    uri = f"file:{Path(project_root) / 'data_store.db'}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    try:
        sentiment_rows, _ = _query_market_table(
            conn, "daily_sentiment", trade_date, required=True
        )
        zt_follow, _ = _query_market_table(
            conn, "zt_follow", trade_date, required=True
        )
        sector_daily, sector_daily_missing = _query_market_table(
            conn, "sector_daily", trade_date, required=False
        )
        sector_radar_daily, sector_radar_missing = _query_market_table(
            conn, "sector_radar_daily", trade_date, required=False
        )
    finally:
        conn.close()

    data_missing = []
    if sector_daily_missing:
        data_missing.append("sector_daily")
    if sector_radar_missing:
        data_missing.append("sector_radar_daily")

    return {
        "as_of": f"{trade_date}T15:00:00+08:00",
        "sentiment": sentiment_rows[0],
        "zt_follow": zt_follow,
        "sector_daily": sector_daily,
        "sector_radar_daily": sector_radar_daily,
        "data_missing": data_missing,
    }


def _load_previous_snapshot(project_root, trade_date):
    cutoff_date = date.fromisoformat(trade_date)
    reports_dir = project_root / "research" / "reports"
    candidates = []

    for snapshot_path in reports_dir.glob("*_hot_sector_ladder.json"):
        match = _SNAPSHOT_NAME_RE.fullmatch(snapshot_path.name)
        if match is None:
            continue
        try:
            snapshot_date = date.fromisoformat(match.group("date"))
        except ValueError:
            continue
        if snapshot_date >= cutoff_date:
            continue
        candidates.append((snapshot_date, snapshot_path.name, snapshot_path))

    candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
    for _, _, snapshot_path in candidates:
        try:
            raw = snapshot_path.read_bytes()
            payload = json.loads(raw.decode("utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            continue
        if not isinstance(payload, dict):
            continue
        return {
            "path": f"research/reports/{snapshot_path.name}",
            "sha256": hashlib.sha256(raw).hexdigest(),
            "payload": payload,
        }

    return None


def build_leader_ladder_context(
    project_root,
    trade_date,
    knowledge_cutoff,
    batch_ids,
):
    root = Path(project_root)
    normalized_batch_ids = _normalize_batch_ids(batch_ids)
    try:
        requested_date = date.fromisoformat(str(trade_date)).isoformat()
    except (TypeError, ValueError) as exc:
        raise ValueError("leader_ladder_trade_date_invalid") from exc
    videos, duplicate_videos = _load_videos(root, normalized_batch_ids)
    review_videos = [
        video for video in videos
        if video.get("market_review_eligible")
    ]
    if videos and not review_videos:
        raise ValueError("leader_ladder_no_market_review_video")
    review_source_dates = sorted({
        str(video.get("source_date") or "")
        for video in review_videos
        if video.get("source_date")
    })
    if review_source_dates and requested_date < review_source_dates[-1]:
        raise ValueError("leader_ladder_trade_date_not_latest_source")
    primary_date = (
        review_source_dates[-1]
        if review_source_dates
        else requested_date
    )
    requested_date_adjusted = primary_date != requested_date
    date_adjustment_reason = (
        "latest_market_review"
        if requested_date_adjusted
        else ""
    )
    for video in videos:
        if not video.get("market_review_eligible"):
            video["date_role"] = "knowledge_context"
        elif video.get("source_date") == primary_date:
            video["date_role"] = "primary_day"
        else:
            video["date_role"] = "historical_context"
    all_source_dates = sorted({
        str(video.get("source_date") or "")
        for video in videos
        if video.get("source_date")
    })
    experience_source_dates = sorted({
        str(video.get("source_date") or "")
        for video in videos
        if (
            video.get("content_role") == "experience_note"
            and video.get("source_date")
        )
    })
    content_role_counts = {}
    for video in videos:
        role = str(video.get("content_role") or "unknown")
        content_role_counts[role] = content_role_counts.get(role, 0) + 1
    context = {
        "schema_version": "leader_ladder_context_v1",
        "trade_date": primary_date,
        "requested_trade_date": requested_date,
        "requested_date_adjusted": requested_date_adjusted,
        "date_adjustment_reason": date_adjustment_reason,
        "knowledge_cutoff": knowledge_cutoff,
        "batch_ids": normalized_batch_ids,
        "videos": videos,
        "source_dates": review_source_dates,
        "all_source_dates": all_source_dates,
        "experience_source_dates": experience_source_dates,
        "content_role_counts": content_role_counts,
        "duplicate_videos": duplicate_videos,
        "duplicate_video_count": len(duplicate_videos),
        "primary_source_date": primary_date,
        "older_source_dates": [
            item for item in review_source_dates if item < primary_date
        ],
        "mixed_date_batch": len(review_source_dates) > 1,
        "market": _load_market(root, primary_date),
        "previous_snapshot": _load_previous_snapshot(
            root,
            primary_date,
        ),
    }
    canonical = json.dumps(
        context,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    context["context_hash"] = hashlib.sha256(
        canonical.encode("utf-8")
    ).hexdigest()
    return context
