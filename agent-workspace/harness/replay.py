# -*- coding: utf-8 -*-
"""Harness Replay：规范化业务结果并报告差异。"""
from __future__ import annotations

from . import models
from .contracts import stable_hash


IGNORED_FIELDS = {
    "run_id",
    "created_at",
    "updated_at",
    "elapsed_ms",
    "duration_ms",
    "event_id",
    "decision_id",
    "schema_version",
    "resume_token",
}


def normalize_result(value):
    if isinstance(value, dict):
        return {
            str(key): normalize_result(item)
            for key, item in sorted(value.items())
            if key not in IGNORED_FIELDS
        }
    if isinstance(value, list):
        return [normalize_result(item) for item in value]
    return value


def _differences(left, right, prefix=""):
    if type(left) is not type(right):
        return [prefix or "result"]
    if isinstance(left, dict):
        result = []
        for key in sorted(set(left) | set(right)):
            path = f"{prefix}.{key}" if prefix else str(key)
            if key not in left or key not in right:
                result.append(path)
            else:
                result.extend(_differences(left[key], right[key], path))
        return result
    if isinstance(left, list):
        if left == right:
            return []
        return [prefix or "result"]
    return [] if left == right else [prefix or "result"]


def compare_results(source, replayed):
    left = normalize_result(source)
    right = normalize_result(replayed)
    different = _differences(left, right)
    return models.ReplayReport(
        status="match" if left == right else "different",
        source_result_hash=stable_hash(left),
        replay_result_hash=stable_hash(right),
        differences=different,
    )


def replay_run(source_run, replay_runner):
    source = dict(source_run or {})
    result = source.get("result") or {}
    replayed = replay_runner(source)
    return compare_results(result, replayed)


__all__ = [
    "IGNORED_FIELDS",
    "normalize_result",
    "compare_results",
    "replay_run",
]
