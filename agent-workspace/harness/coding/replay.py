from __future__ import annotations

import hashlib
import json
from datetime import datetime


def _canonical(value):
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )


def _hash(value):
    return hashlib.sha256(
        _canonical(value).encode("utf-8")
    ).hexdigest()


def _tests(value):
    rows = [
        {
            "command_id": str(item.get("command_id") or ""),
            "status": str(item.get("status") or ""),
        }
        for item in value or ()
        if isinstance(item, dict)
    ]
    return sorted(rows, key=lambda item: item["command_id"])


def build_code_replay_manifest(
    *,
    mission,
    bundle,
    test_reports,
    environment,
):
    payload = {
        "kind": "code_replay",
        "mission_id": str(
            (mission or {}).get("mission_id") or ""
        ),
        "base_commit": str(
            (mission or {}).get("base_commit")
            or (bundle or {}).get("base_commit")
            or ""
        ),
        "patch_hash": str((bundle or {}).get("diff_hash") or ""),
        "environment": dict(environment or {}),
        "tests": _tests(test_reports),
        "generated_at": datetime.now().astimezone().isoformat(
            timespec="seconds"
        ),
    }
    payload["manifest_hash"] = _hash(payload)
    return payload


def compare_code_replay(source, replayed):
    source = dict(source or {})
    replayed = dict(replayed or {})
    incomparable = []
    if dict(source.get("environment") or {}) != dict(
        replayed.get("environment") or {}
    ):
        incomparable.append("environment")
    if str(source.get("base_commit") or "") != str(
        replayed.get("base_commit") or ""
    ):
        incomparable.append("base_commit")
    if incomparable:
        return {
            "status": "incomparable",
            "differences": [],
            "incomparable_reasons": incomparable,
        }
    differences = []
    if str(source.get("patch_hash") or "") != str(
        replayed.get("patch_hash") or ""
    ):
        differences.append("patch_hash")
    if _tests(source.get("tests")) != _tests(replayed.get("tests")):
        differences.append("tests")
    return {
        "status": "different" if differences else "match",
        "differences": differences,
        "incomparable_reasons": [],
    }


__all__ = [
    "build_code_replay_manifest",
    "compare_code_replay",
]
