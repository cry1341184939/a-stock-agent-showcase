# -*- coding: utf-8 -*-
"""Harness 的公共版本、JSON 规范化和稳定哈希。"""
from __future__ import annotations

import hashlib
import json


SCHEMA_VERSION = 1
RUN_STATUSES = {
    "created",
    "running",
    "waiting_confirmation",
    "succeeded",
    "failed",
    "cancelled",
}
FINAL_RUN_STATUSES = {"succeeded", "failed", "cancelled"}


def canonical_json(value):
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def stable_hash(value):
    return hashlib.sha256(
        canonical_json(value).encode("utf-8")
    ).hexdigest()


def require_run_status(status):
    if status not in RUN_STATUSES:
        raise ValueError("invalid_run_status")
    return status


__all__ = [
    "SCHEMA_VERSION",
    "RUN_STATUSES",
    "FINAL_RUN_STATUSES",
    "canonical_json",
    "stable_hash",
    "require_run_status",
]
