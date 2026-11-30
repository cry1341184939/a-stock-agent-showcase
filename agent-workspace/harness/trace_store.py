# -*- coding: utf-8 -*-
"""只追加的 Harness Trace，带序号、重连和敏感字段脱敏。"""
from __future__ import annotations

import json
import os
import uuid
from datetime import datetime
from pathlib import Path

from . import models
from .contracts import canonical_json


SENSITIVE_KEYS = {"token", "secret", "apiKey", "password"}


def _redact(value):
    if isinstance(value, dict):
        return {
            str(key): (
                "[REDACTED]"
                if any(part.lower() in str(key).lower() for part in SENSITIVE_KEYS)
                else _redact(item)
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact(item) for item in value]
    return value


class TraceStore:
    def __init__(self, path, clock=None):
        self.path = Path(path)
        self.clock = clock or (lambda: datetime.now().astimezone())

    def next_sequence(self):
        return len(self.read()) + 1

    def append(self, value):
        payload = _redact(dict(value or {}))
        payload["schema_version"] = 1
        payload["sequence"] = self.next_sequence()
        payload.setdefault("event_id", "evt_" + uuid.uuid4().hex)
        payload.setdefault("occurred_at", self.clock().isoformat())
        payload.pop("schema_version", None)
        event = models.TraceEvent(**payload)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(canonical_json(event.to_dict()) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        return event

    def read(self, after_seq=0):
        if not self.path.exists():
            return []
        rows = [
            json.loads(line)
            for line in self.path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        return [
            row for row in rows
            if int(row["sequence"]) > int(after_seq)
        ]


__all__ = ["TraceStore"]
