from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from .contracts import GUI_ACTION_TYPES, GUI_FORBIDDEN_ACTIONS


def _hash(value):
    raw = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


@dataclass(frozen=True)
class GUIAction:
    action_id: str
    observation_id: str
    window_id: int
    action_type: str
    arguments: dict = field(default_factory=dict)
    purpose: str = ""


class GUIActionGuard:
    def __init__(self, *, observation_ttl_seconds=30, clock=None):
        self.observation_ttl_seconds = max(
            1,
            min(int(observation_ttl_seconds or 30), 300),
        )
        self.clock = clock or (
            lambda: datetime.now(timezone.utc)
        )
        self._observations = {}

    def _now(self):
        value = self.clock()
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)

    def register_observation(self, payload):
        data = dict(payload or {})
        window_id = int(data.get("window_id") or 0)
        if window_id <= 0:
            raise ValueError("window_id_invalid")
        observation_id = (
            str(data.get("observation_id") or "").strip()
            or "obs_" + uuid.uuid4().hex
        )
        captured_at = self._now()
        state_payload = {
            "window_id": window_id,
            "window_title": str(data.get("window_title") or ""),
            "screenshot_id": str(data.get("screenshot_id") or ""),
            "accessibility_hash": str(
                data.get("accessibility_hash") or ""
            ),
            "focused_element": str(
                data.get("focused_element") or ""
            ),
        }
        observation = {
            "observation_id": observation_id,
            **state_payload,
            "state_hash": (
                str(data.get("state_hash") or "").strip()
                or _hash(state_payload)
            ),
            "captured_at": captured_at.isoformat(timespec="seconds"),
            "expires_at": (
                captured_at
                + timedelta(seconds=self.observation_ttl_seconds)
            ),
            "used": False,
        }
        self._observations[observation_id] = observation
        return {
            key: value
            for key, value in observation.items()
            if key != "expires_at"
        }

    def _observation(self, observation_id):
        observation = self._observations.get(str(observation_id or ""))
        if observation is None:
            raise ValueError("observation_not_found")
        if observation["used"]:
            raise ValueError("observation_consumed")
        if self._now() > observation["expires_at"]:
            raise ValueError("observation_expired")
        return observation

    @staticmethod
    def _integer(arguments, key, required=False):
        value = arguments.get(key)
        if value is None:
            if required:
                raise ValueError(key + "_required")
            return None
        if isinstance(value, bool):
            raise ValueError(key + "_invalid")
        try:
            return int(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(key + "_invalid") from exc

    def prepare(self, action):
        if not isinstance(action, GUIAction):
            raise ValueError("action_invalid")
        action_type = str(action.action_type or "").strip()
        if action_type in GUI_FORBIDDEN_ACTIONS:
            raise ValueError("action_forbidden")
        if action_type not in GUI_ACTION_TYPES:
            raise ValueError("action_not_allowed")
        observation = self._observation(action.observation_id)
        if int(action.window_id) != int(observation["window_id"]):
            raise ValueError("window_mismatch")
        arguments = dict(action.arguments or {})
        if action_type == "click_coordinate":
            if (
                str(arguments.get("screenshot_id") or "")
                != observation["screenshot_id"]
                or not observation["screenshot_id"]
            ):
                raise ValueError("screenshot_mismatch")
            self._integer(arguments, "x", required=True)
            self._integer(arguments, "y", required=True)
        elif action_type in {
            "click_element",
            "set_value",
            "secondary_action",
        }:
            self._integer(arguments, "element_index", required=True)
        elif action_type == "type_text":
            if not str(arguments.get("text") or ""):
                raise ValueError("text_required")
        elif action_type == "press_key":
            key = str(arguments.get("key") or "").strip()
            if not key:
                raise ValueError("key_required")
            parts = {
                item.strip().casefold()
                for item in key.split("+")
            }
            if parts & {
                "meta",
                "windows",
                "win",
                "cmd",
                "command",
                "super",
                "os",
            }:
                raise ValueError("action_forbidden")
        elif action_type == "scroll":
            self._integer(arguments, "x", required=True)
            self._integer(arguments, "y", required=True)
            self._integer(arguments, "scroll_x", required=True)
            self._integer(arguments, "scroll_y", required=True)
        elif action_type == "drag":
            for key in ("from_x", "from_y", "to_x", "to_y"):
                self._integer(arguments, key, required=True)
        observation["used"] = True
        return {
            "ok": True,
            "action": {
                "action_id": action.action_id,
                "observation_id": action.observation_id,
                "window_id": int(action.window_id),
                "action_type": action_type,
                "arguments": arguments,
                "purpose": str(action.purpose or ""),
            },
            "observation": {
                key: value
                for key, value in observation.items()
                if key != "expires_at"
            },
        }

    def execute(self, action, adapter):
        try:
            prepared = self.prepare(action)
        except Exception as exc:
            return {
                "ok": False,
                "status": "denied",
                "action_id": action.action_id if action else "",
                "observation_id": (
                    action.observation_id if action else ""
                ),
                "retryable": False,
                "error_code": str(exc)[:160],
            }
        try:
            result = adapter.perform(
                dict(prepared["action"]),
                dict(prepared["observation"]),
            )
        except Exception as exc:
            return {
                "ok": False,
                "status": "unknown",
                "action_id": action.action_id if action else "",
                "observation_id": (
                    action.observation_id if action else ""
                ),
                "retryable": False,
                "error_code": str(exc)[:160],
            }
        result = dict(result or {})
        status = str(result.get("status") or "").strip()
        if not status:
            status = "succeeded" if result.get("ok") else "unknown"
        return {
            "ok": bool(result.get("ok")),
            "status": status,
            "action_id": action.action_id,
            "observation_id": action.observation_id,
            "message": str(result.get("message") or ""),
            "result_hash": str(result.get("result_hash") or ""),
            "retryable": (
                False if status in {"unknown", "failed"} else False
            ),
        }


__all__ = ["GUIAction", "GUIActionGuard"]
