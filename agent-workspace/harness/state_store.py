# -*- coding: utf-8 -*-
"""Harness State 的原子持久化和恢复校验。"""
from __future__ import annotations

import json
import os
from dataclasses import fields
from pathlib import Path

from . import models
from .contracts import SCHEMA_VERSION, canonical_json


STATE_FIELDS = {item.name for item in fields(models.State)}


class StateStore:
    def __init__(self, root):
        self.root = Path(root)

    def path_for(self, run_id):
        return self.root / (str(run_id) + ".json")

    def save(self, state):
        if not isinstance(state, models.State):
            raise ValueError("invalid_state")
        path = self.path_for(state.run_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(".json.tmp")
        temp.write_text(
            canonical_json(state.to_dict()),
            encoding="utf-8",
        )
        os.replace(temp, path)
        return state

    def load(self, run_id, expected_scenario_hash=""):
        path = self.path_for(run_id)
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            raise ValueError("invalid_state") from exc
        if not isinstance(payload, dict):
            raise ValueError("invalid_state")
        if payload.get("schema_version") != SCHEMA_VERSION:
            raise ValueError("unsupported_state_version")
        if expected_scenario_hash and (
            payload.get("scenario_hash") != expected_scenario_hash
        ):
            raise ValueError("scenario_hash_mismatch")
        values = {
            key: value
            for key, value in payload.items()
            if key in STATE_FIELDS
        }
        try:
            return models.State(**values)
        except Exception as exc:
            raise ValueError("invalid_state") from exc


__all__ = ["StateStore"]
