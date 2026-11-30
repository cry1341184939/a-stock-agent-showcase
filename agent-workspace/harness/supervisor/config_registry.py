from __future__ import annotations

from harness.contracts import stable_hash


REGISTERED_PATHS = {
    "notify.daily_signal_limit": int,
    "notify.wechat.bridge.provider": str,
    "signals.daily_signal_limit": int,
    "intraday_ai.enabled": bool,
    "ai.api_key": str,
    "data_store.retention_days": int,
}
SENSITIVE_MARKERS = ("key", "token", "secret", "password")


def _flatten(payload, prefix=""):
    result = {}
    for key, value in dict(payload or {}).items():
        path = str(key) if not prefix else prefix + "." + str(key)
        if isinstance(value, dict):
            result.update(_flatten(value, path))
        else:
            result[path] = value
    return result


def _mask(path, value):
    if any(marker in path.lower() for marker in SENSITIVE_MARKERS):
        return "***"
    return value


def inspect_config(payload):
    flat = _flatten(payload)
    known = {}
    unknown = []
    invalid = []
    for path, value in sorted(flat.items()):
        expected = REGISTERED_PATHS.get(path)
        if expected is None:
            unknown.append(path)
            continue
        if not isinstance(value, expected):
            invalid.append(path)
            continue
        known[path] = _mask(path, value)
    return {
        "snapshot_hash": stable_hash(payload or {}),
        "values": known,
        "unknown_keys": unknown,
        "invalid_types": invalid,
        "writes_allowed": False,
    }


__all__ = ["REGISTERED_PATHS", "inspect_config"]
