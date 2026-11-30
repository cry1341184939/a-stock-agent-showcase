from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any


SCOPES = frozenset({
    "main",
    "research",
    "etf",
    "stock",
    "panel",
    "message",
    "workspace",
    "system",
})
TRUST_LEVELS = frozenset({
    "verified",
    "user_provided",
    "system_derived",
    "model_generated",
    "external_unverified",
    "untrusted",
})
RETENTION_STATUSES = frozenset({"active", "suppressed"})
FACT_STATUSES = frozenset({
    "candidate",
    "active",
    "retracted",
    "suppressed",
})
ENTITY_TYPES = frozenset({
    "stock",
    "etf",
    "person",
    "project",
    "task",
    "topic",
    "system",
})
EPISODE_KINDS = frozenset({
    "message",
    "tool_call",
    "decision",
    "error",
    "result",
    "checkpoint",
    "system",
})
MAX_CONTENT_CHARS = 65536
MAX_SUMMARY_CHARS = 2000
MAX_SOURCE_REFS = 64
MAX_METADATA_CHARS = 16384


class MemoryError(ValueError):
    def __init__(self, code: str, message: str = "", details=None):
        self.code = str(code or "memory_error")
        self.message = str(message or self.code)
        self.details = dict(details or {})
        super().__init__(self.code)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(
        timespec="seconds"
    )


def normalize_time(value=None, *, default="") -> str:
    text = str(value or "").strip()
    if not text:
        text = str(default or "").strip()
    if not text:
        return utc_now()
    try:
        parsed = datetime.fromisoformat(
            text.replace("Z", "+00:00")
        )
    except ValueError as exc:
        raise MemoryError(
            "memory_time_invalid",
            "记忆时间格式非法",
            {"value": text[:80]},
        ) from exc
    if parsed.tzinfo is None:
        parsed = parsed.astimezone()
    return parsed.astimezone(timezone.utc).isoformat(
        timespec="seconds"
    )


def canonical_json(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )


def stable_hash(value: Any) -> str:
    return hashlib.sha256(
        canonical_json(value).encode("utf-8")
    ).hexdigest()


def stable_id(prefix: str, *parts: Any) -> str:
    digest = hashlib.sha256()
    for part in parts:
        digest.update(
            str(part if part is not None else "").encode("utf-8")
        )
        digest.update(b"\x00")
    return str(prefix) + digest.hexdigest()[:32]


def normalize_scope(value: Any) -> str:
    scope = str(value or "").strip().lower()
    if scope not in SCOPES:
        raise MemoryError(
            "scope_invalid",
            "记忆作用域未登记",
            {"scope": scope},
        )
    return scope


def normalize_scopes(scope: Any = None, scopes=None) -> tuple[str, ...]:
    candidates = list(scopes or ())
    if scope:
        candidates.insert(0, scope)
    result = []
    for item in candidates:
        normalized = normalize_scope(item)
        if normalized not in result:
            result.append(normalized)
    if not result:
        raise MemoryError("scope_required", "至少需要一个记忆作用域")
    return tuple(result)


def normalize_trust(value: Any, *, default: str = "system_derived") -> str:
    trust = str(value or default).strip().lower()
    if trust not in TRUST_LEVELS:
        raise MemoryError(
            "trust_level_invalid",
            "记忆信任级别未登记",
            {"trust_level": trust},
        )
    return trust


def normalize_entity_type(value: Any, *, default: str = "topic") -> str:
    entity_type = str(value or default).strip().lower()
    if entity_type not in ENTITY_TYPES:
        raise MemoryError(
            "entity_type_invalid",
            "实体类型未登记",
            {"entity_type": entity_type},
        )
    return entity_type


def normalize_source_refs(values: Any) -> list[Any]:
    if values is None:
        return []
    if isinstance(values, (str, dict)):
        values = [values]
    if not isinstance(values, (list, tuple, set)):
        raise MemoryError(
            "source_refs_invalid",
            "记忆来源格式非法",
        )
    result = []
    for value in values:
        if isinstance(value, str):
            text = value.strip()
            if text:
                result.append(text)
        elif isinstance(value, dict):
            if value:
                result.append(dict(value))
        else:
            text = str(value or "").strip()
            if text:
                result.append(text)
        if len(result) >= MAX_SOURCE_REFS:
            break
    return result
