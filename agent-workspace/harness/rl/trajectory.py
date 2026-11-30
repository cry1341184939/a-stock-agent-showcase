from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

from harness.contracts import canonical_json, stable_hash
from harness.supervisor.redaction import redact_value


def _now():
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


@dataclass(frozen=True)
class RLEpisode:
    episode_id: str
    task_id: str
    family: str
    split: str
    policy_id: str
    actions: list = field(default_factory=list)
    observations: list = field(default_factory=list)
    result: dict = field(default_factory=dict)
    reward_breakdown: dict = field(default_factory=dict)
    total_reward: float = 0.0
    token_usage: dict = field(default_factory=dict)
    source_refs: tuple = ()
    env_version: str = "agentic-rl-env-v1"
    task_version: str = "agentic-rl-tasks-v1"
    created_at: str = ""

    def __post_init__(self):
        if not self.episode_id or not self.task_id or not self.policy_id:
            raise ValueError("rl_episode_field_required")
        if not self.created_at:
            object.__setattr__(self, "created_at", _now())

    def to_dict(self):
        payload = asdict(self)
        payload["source_refs"] = list(self.source_refs)
        return redact_value(payload)

    @classmethod
    def from_dict(cls, value):
        payload = dict(value or {})
        payload.pop("episode_hash", None)
        payload["source_refs"] = tuple(payload.get("source_refs") or ())
        return cls(**payload)

    def with_hash(self):
        payload = self.to_dict()
        payload["episode_hash"] = stable_hash(payload)
        return payload


class RLEpisodeStore:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def append(self, episode):
        if not isinstance(episode, RLEpisode):
            raise TypeError("rl_episode_required")
        payload = redact_value(episode.with_hash())
        existing = None
        for row in self.raw_rows():
            if row.get("episode_id") == episode.episode_id:
                existing = row
                break
        if existing is not None:
            existing_semantic = {
                key: value
                for key, value in existing.items()
                if key not in {"created_at", "episode_hash"}
            }
            payload_semantic = {
                key: value
                for key, value in payload.items()
                if key not in {"created_at", "episode_hash"}
            }
            if existing_semantic != payload_semantic:
                raise ValueError("episode_id_conflict")
            return existing
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(canonical_json(payload) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        return payload

    def raw_rows(self):
        if not self.path.exists():
            return []
        rows = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            payload = json.loads(line)
            expected = str(payload.pop("episode_hash", ""))
            actual = stable_hash(payload)
            if not expected or actual != expected:
                raise ValueError("episode_hash_mismatch")
            payload["episode_hash"] = expected
            rows.append(payload)
        return rows

    def list(self):
        return [RLEpisode.from_dict(item) for item in self.raw_rows()]

    def health(self):
        rows = self.raw_rows()
        return {
            "ok": True,
            "episodes": len(rows),
            "path": str(self.path),
            "last_hash": rows[-1]["episode_hash"] if rows else "",
        }


__all__ = ["RLEpisode", "RLEpisodeStore"]
