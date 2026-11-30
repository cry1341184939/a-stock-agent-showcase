from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path

from .regressions import default_manifest


GATE_VERSION = "agent-release-gate-v1"
REPORT_RELATIVE_PATH = Path("cache") / "agent_release_gate.json"
PROJECT_ROOT = Path(__file__).resolve().parents[4]


def _path(root):
    return Path(root).resolve() / REPORT_RELATIVE_PATH


def _now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _atomic_write(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    os.replace(temp, path)


def run_release_gate(
    *,
    root,
    source_hash,
    test_runner,
    now_provider=None,
):
    manifest = default_manifest()
    runner_result = {}
    try:
        runner_result = dict(test_runner() or {})
    except Exception as exc:
        runner_result = {
            "ok": False,
            "tests": [],
            "error": type(exc).__name__ + ":" + str(exc)[:180],
        }
    tests = [
        str(item)
        for item in runner_result.get("tests") or []
        if str(item)
    ]
    manifest_verified = bool(manifest.verify())
    runner_ok = bool(runner_result.get("ok"))
    report = {
        "gate_version": GATE_VERSION,
        "ok": bool(
            source_hash
            and manifest_verified
            and runner_ok
            and tests
        ),
        "source_fingerprint": str(source_hash or ""),
        "manifest_id": manifest.manifest_id,
        "manifest_version": manifest.version,
        "manifest_hash": manifest.manifest_hash,
        "manifest_verified": manifest_verified,
        "case_count": len(manifest.cases),
        "tests": tests,
        "runner": runner_result,
        "checked_at": (
            now_provider()
            if callable(now_provider)
            else _now()
        ),
    }
    _atomic_write(_path(root), report)
    return report


def load_release_gate(root, source_hash):
    path = _path(root)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        return {
            "ok": False,
            "status": "missing",
            "error": type(exc).__name__,
            "path": str(path),
        }
    manifest = default_manifest()
    ok = bool(
        payload.get("gate_version") == GATE_VERSION
        and payload.get("ok")
        and payload.get("source_fingerprint") == str(source_hash or "")
        and payload.get("manifest_hash") == manifest.manifest_hash
        and payload.get("tests")
    )
    return {
        **payload,
        "ok": ok,
        "status": "verified" if ok else "mismatch",
        "path": str(path),
    }


__all__ = [
    "GATE_VERSION",
    "PROJECT_ROOT",
    "REPORT_RELATIVE_PATH",
    "load_release_gate",
    "run_release_gate",
]
