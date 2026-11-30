from __future__ import annotations

import re


SENSITIVE_MARKERS = (
    "authorization",
    "api_key",
    "apikey",
    "token",
    "secret",
    "password",
    "cookie",
)
BEARER_RE = re.compile(
    r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+"
)
ASSIGNMENT_RE = re.compile(
    r"(?i)\b(token|secret|password|api_key|apikey)"
    r"\s*[=:]\s*[^\s,;]+"
)
SK_RE = re.compile(r"\bsk-[A-Za-z0-9_-]{8,}\b")
CAMEL_BOUNDARY_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")

_SENSITIVE_EXACT_KEYS = {
    "authorization",
    "api_key",
    "apikey",
    "token",
    "secret",
    "password",
    "cookie",
}
_SENSITIVE_SUFFIXES = (
    "_token",
    "_secret",
    "_password",
    "_api_key",
    "_apikey",
    "_authorization",
)
_SENSITIVE_PREFIXES = (
    "authorization",
    "cookie",
    "password",
    "secret",
)


def redact_text(value):
    text = str(value or "")
    text = BEARER_RE.sub("Bearer ***", text)
    text = ASSIGNMENT_RE.sub(
        lambda match: match.group(1) + "=***",
        text,
    )
    return SK_RE.sub("***", text)


def _sensitive_key(key):
    normalized = CAMEL_BOUNDARY_RE.sub("_", str(key or ""))
    normalized = re.sub(
        r"[^a-z0-9]+",
        "_",
        normalized.lower(),
    ).strip("_")
    return (
        normalized in _SENSITIVE_EXACT_KEYS
        or normalized.endswith(_SENSITIVE_SUFFIXES)
        or normalized.startswith(_SENSITIVE_PREFIXES)
    )


def redact_value(value):
    if isinstance(value, dict):
        return {
            key: (
                "***"
                if _sensitive_key(key)
                else redact_value(item)
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact_value(item) for item in value]
    if isinstance(value, tuple):
        return tuple(redact_value(item) for item in value)
    if isinstance(value, str):
        return redact_text(value)
    return value


def contains_secret(value):
    if isinstance(value, dict):
        return any(
            _sensitive_key(key) or contains_secret(item)
            for key, item in value.items()
        )
    if isinstance(value, (list, tuple)):
        return any(contains_secret(item) for item in value)
    if not isinstance(value, str):
        return False
    return bool(
        BEARER_RE.search(value)
        or ASSIGNMENT_RE.search(value)
        or SK_RE.search(value)
    )


__all__ = [
    "SENSITIVE_MARKERS",
    "redact_text",
    "redact_value",
    "contains_secret",
]
