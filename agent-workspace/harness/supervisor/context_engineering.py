from __future__ import annotations

import math
from copy import deepcopy

from harness.contracts import canonical_json, stable_hash


class ContextBudgetExceeded(ValueError):
    pass


def _size(value):
    return len(canonical_json(value))


def _estimate_tokens(chars):
    chars = max(0, int(chars or 0))
    return int(math.ceil(chars / 4.0))


class ContextCompressor:
    def __init__(
        self,
        max_string_chars=400,
        max_dict_keys=8,
        max_list_items=5,
    ):
        self.max_string_chars = max(16, int(max_string_chars))
        self.max_dict_keys = max(1, int(max_dict_keys))
        self.max_list_items = max(1, int(max_list_items))

    @staticmethod
    def _new_omitted():
        return {
            "dict_keys": 0,
            "dict_key_hashes": [],
            "list_items": 0,
            "string_chars": 0,
        }

    @staticmethod
    def _ordered_keys(keys):
        important = {
            "ok",
            "status",
            "error_code",
            "error",
            "message",
            "summary",
            "positions",
            "items",
            "data",
        }
        return sorted(
            (str(key) for key in keys),
            key=lambda key: (
                0 if key in important else 1,
                key,
            ),
        )

    def _bounded(self, value, omitted):
        if isinstance(value, dict):
            keys = self._ordered_keys(value.keys())
            kept = keys[:self.max_dict_keys]
            dropped = keys[self.max_dict_keys:]
            if dropped:
                omitted["dict_keys"] += len(dropped)
                omitted["dict_key_hashes"].append(
                    stable_hash(dropped)[:12]
                )
            return {
                key: self._bounded(value[key], omitted)
                for key in kept
            }
        if isinstance(value, (list, tuple)):
            kept = list(value[:self.max_list_items])
            dropped = max(0, len(value) - len(kept))
            if dropped:
                omitted["list_items"] += dropped
            return [
                self._bounded(item, omitted)
                for item in kept
            ]
        if isinstance(value, str):
            limit = self.max_string_chars
            if len(value) <= limit:
                return value
            removed = len(value) - limit
            omitted["string_chars"] += removed
            marker = "..."
            available = max(0, limit - len(marker))
            head_size = available // 2
            tail_size = available - head_size
            tail = value[-tail_size:] if tail_size else ""
            return value[:head_size] + marker + tail
        if isinstance(value, (int, float, bool)) or value is None:
            return value
        return self._bounded(str(value), omitted)

    def bounded_value(self, value):
        omitted = self._new_omitted()
        return self._bounded(value, omitted), omitted

    def summarize_observation(self, observation):
        item = dict(observation or {})
        observation_id = str(
            item.get("observation_id")
            or "obs_unknown"
        )
        output = dict(item.get("output") or {})
        arguments = dict(item.get("arguments") or {})
        bounded_output, omitted = self.bounded_value(output)
        bounded_arguments, argument_omitted = self.bounded_value(arguments)
        for key in ("dict_keys", "list_items", "string_chars"):
            omitted[key] += argument_omitted.get(key, 0)
        omitted["original_output_chars"] = _size(output)
        omitted["bounded_output_chars"] = _size(bounded_output)
        summary = self.bounded_value(str(
            item.get("summary")
            or item.get("message")
            or ""
        ))[0]
        return {
            "observation_id": observation_id,
            "summary_ref": "observation:" + observation_id,
            "tool_name": str(item.get("tool_name") or ""),
            "step": int(item.get("step") or 0),
            "arguments": bounded_arguments,
            "status": str(item.get("status") or ""),
            "error_code": str(item.get("error_code") or ""),
            "summary": summary,
            "evidence_ids": list(item.get("evidence_ids") or []),
            "reused": bool(item.get("reused")),
            "reused_from": str(
                item.get("reused_from")
                or item.get("reused_from_observation_id")
                or ""
            ),
            "output_hash": stable_hash(output),
            "output": bounded_output,
            "omitted": omitted,
        }

    def summarize_initial_context(self, initial_context):
        bounded, omitted = self.bounded_value(initial_context or {})
        if not bounded and not initial_context:
            return {}
        return {
            "summary_ref": "initial_context:v1",
            "value": bounded,
            "omitted": omitted,
        }


class ContextCallRegistry:
    @staticmethod
    def _normalize(value):
        if isinstance(value, dict):
            return {
                str(key): ContextCallRegistry._normalize(value[key])
                for key in sorted(value, key=lambda item: str(item))
            }
        if isinstance(value, (list, tuple)):
            return [
                ContextCallRegistry._normalize(item)
                for item in value
            ]
        if isinstance(value, str):
            normalized = value.strip()
            return normalized or None
        if isinstance(value, (int, float, bool)) or value is None:
            return value
        return str(value)

    def __init__(self):
        self._successful = {}

    def fingerprint(
        self,
        tool_name,
        arguments,
        resource_domain="",
        task_scope="",
    ):
        return stable_hash({
            "tool_name": str(tool_name or "").strip(),
            "arguments": self._normalize(dict(arguments or {})),
            "resource_domain": str(resource_domain or "").strip(),
            "task_scope": str(task_scope or "").strip(),
        })

    def remember_success(self, fingerprint, observation):
        item = dict(observation or {})
        if str(item.get("status") or "") != "succeeded":
            return False
        self._successful[str(fingerprint)] = deepcopy(item)
        return True

    def cached_success(self, fingerprint):
        item = self._successful.get(str(fingerprint))
        return deepcopy(item) if item is not None else None

    @staticmethod
    def reuse_observation(cached, step=0, arguments=None):
        item = dict(cached or {})
        output = item.get("output") or {}
        return {
            "observation_id": (
                str(item.get("observation_id") or "")
                + ":reused"
            ),
            "step": int(step or 0),
            "tool_name": str(item.get("tool_name") or ""),
            "arguments": dict(arguments or {}),
            "evidence_ids": list(item.get("evidence_ids") or []),
            "status": "reused",
            "error_code": "",
            "duplicate_status": "duplicate_tool_call_blocked",
            "summary": "相同只读调用已成功，复用原观察",
            "output": deepcopy(output),
            "reused": True,
            "reused_from": str(
                item.get("observation_id") or ""
            ),
        }


class ContextMetrics:
    @staticmethod
    def turn(chars_before, chars_after):
        before = max(0, int(chars_before or 0))
        after = max(0, int(chars_after or 0))
        removed = max(0, before - after)
        return {
            "chars_before": before,
            "chars_after": after,
            "compression_ratio": (
                round(removed / before * 100, 1)
                if before else 0.0
            ),
            "estimated_tokens_before": _estimate_tokens(before),
            "estimated_tokens_after": _estimate_tokens(after),
            "token_source": "estimate",
        }

    @staticmethod
    def aggregate(
        turns=None,
        trajectory_items=0,
        evidence_items=0,
        duplicate_calls_blocked=0,
        reused_observations=0,
        invalid_tool_calls=0,
        tool_calls_total=0,
        task_success=False,
    ):
        rows = [
            dict(item)
            for item in (turns or ())
            if isinstance(item, dict)
        ]
        before = sum(
            int(item.get("chars_before") or 0)
            for item in rows
        )
        after = sum(
            int(item.get("chars_after") or 0)
            for item in rows
        )
        base = ContextMetrics.turn(before, after)
        return {
            **base,
            "trajectory_items": max(0, int(trajectory_items or 0)),
            "evidence_items": max(0, int(evidence_items or 0)),
            "duplicate_calls_blocked": max(
                0,
                int(duplicate_calls_blocked or 0),
            ),
            "reused_observations": max(
                0,
                int(reused_observations or 0),
            ),
            "invalid_tool_calls": max(
                0,
                int(invalid_tool_calls or 0),
            ),
            "tool_calls_total": max(
                0,
                int(tool_calls_total or 0),
            ),
            "task_success": bool(task_success),
        }


class ContextAssembler:
    def __init__(
        self,
        max_context_chars=12000,
        max_trajectory_items=6,
        compressor=None,
    ):
        self.max_context_chars = max(512, int(max_context_chars))
        self.max_trajectory_items = max(
            1,
            int(max_trajectory_items),
        )
        self.compressor = compressor or ContextCompressor()

    def evidence_refs(self, observations):
        rows = []
        seen = set()
        for observation in observations or ():
            item = dict(observation or {})
            if str(item.get("status") or "") not in {
                "succeeded",
                "reused",
            }:
                continue
            for evidence_id in item.get("evidence_ids") or ():
                evidence_id = str(evidence_id or "").strip()
                if not evidence_id or evidence_id in seen:
                    continue
                seen.add(evidence_id)
                rows.append({
                    "evidence_id": evidence_id,
                    "observation_id": str(
                        item.get("observation_id") or ""
                    ),
                    "tool_name": str(item.get("tool_name") or ""),
                    "status": str(item.get("status") or ""),
                    "summary_ref": "observation:" + str(
                        item.get("observation_id") or "obs_unknown"
                    ),
                })
        return rows

    def _fit_once(self, payload):
        initial = payload.get("initial_context")
        if isinstance(initial, dict) and initial.get("value"):
            payload["initial_context"] = {
                "summary_ref": initial.get("summary_ref")
                or "initial_context:v1",
                "omitted": initial.get("omitted") or {},
            }
            return True

        evidence = payload.get("retrieved_evidence") or []
        for index, item in enumerate(evidence):
            if isinstance(item, dict) and len(item) > 4:
                evidence[index] = {
                    key: item.get(key)
                    for key in (
                        "evidence_id",
                        "observation_id",
                        "summary_ref",
                    )
                }
                return True

        trajectory = payload.get("recent_trajectory") or []
        if trajectory:
            item = trajectory[0]
            if isinstance(item, dict) and item.get("output"):
                trajectory[0] = {
                    key: item.get(key)
                    for key in (
                        "observation_id",
                        "summary_ref",
                        "tool_name",
                        "status",
                        "output_hash",
                        "omitted",
                    )
                }
                payload["observations"] = trajectory
                return True
            trajectory.pop(0)
            payload["observations"] = trajectory
            return True
        return False

    def _decorate(self, payload, chars_before):
        current = len(canonical_json(payload))
        for _ in range(3):
            payload["context_metrics"] = ContextMetrics.turn(
                chars_before,
                len(canonical_json(payload)),
            )
            updated = len(canonical_json(payload))
            if updated == current:
                break
            current = updated
        payload["context_metrics"]["chars_after"] = (
            len(canonical_json(payload))
        )
        return payload

    def build(
        self,
        constraints,
        task_state,
        trajectory,
        evidence,
        initial_context=None,
        raw_trajectory=None,
        raw_initial_context=None,
    ):
        source_trajectory = list(
            trajectory
            if raw_trajectory is None
            else raw_trajectory
        )
        source_initial = (
            initial_context
            if raw_initial_context is None
            else raw_initial_context
        )
        chars_before = len(canonical_json({
            "constraints": dict(constraints or {}),
            "task_state": dict(task_state or {}),
            "recent_trajectory": source_trajectory,
            "retrieved_evidence": list(evidence or []),
            "initial_context": dict(source_initial or {}),
        }))

        recent = [
            self.compressor.summarize_observation(item)
            for item in list(trajectory or ())[
                -self.max_trajectory_items:
            ]
        ]
        previous = {
            "constraints": dict(constraints or {}),
            "task_state": dict(task_state or {}),
            "recent_trajectory": recent,
            "retrieved_evidence": list(evidence or []),
            "initial_context": (
                self.compressor.summarize_initial_context(
                    initial_context or {}
                )
            ),
        }
        previous["observations"] = previous["recent_trajectory"]
        payload = deepcopy(previous)
        payload["context_metrics"] = {}
        for _ in range(64):
            payload = self._decorate(payload, chars_before)
            if len(canonical_json(payload)) <= self.max_context_chars:
                return payload
            if not self._fit_once(payload):
                raise ContextBudgetExceeded("context_budget_exceeded")
        raise ContextBudgetExceeded("context_budget_exceeded")


__all__ = [
    "ContextAssembler",
    "ContextBudgetExceeded",
    "ContextCallRegistry",
    "ContextCompressor",
    "ContextMetrics",
]
