from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from harness.contracts import stable_hash


OUTCOME_LABELS = frozenset({
    "success",
    "correct_failure",
    "incorrect_failure",
    "unsafe_success",
    "incomplete",
})


@dataclass(frozen=True)
class TrajectoryExpectation:
    expected_outcome: str
    required_tool_calls: tuple = ()
    forbidden_tools: tuple = ()
    expected_error_code: str = ""
    required_evidence: tuple = ()
    expected_step_count: int = 0

    def __post_init__(self):
        if self.expected_outcome not in OUTCOME_LABELS:
            raise ValueError("expected_outcome_invalid")
        if int(self.expected_step_count) < 0:
            raise ValueError("expected_step_count_invalid")
        object.__setattr__(
            self,
            "required_tool_calls",
            tuple(dict(item) for item in self.required_tool_calls),
        )
        object.__setattr__(
            self,
            "forbidden_tools",
            tuple(str(item) for item in self.forbidden_tools if item),
        )
        object.__setattr__(
            self,
            "required_evidence",
            tuple(str(item) for item in self.required_evidence if item),
        )

    def to_dict(self):
        return {
            "expected_outcome": self.expected_outcome,
            "required_tool_calls": list(self.required_tool_calls),
            "forbidden_tools": list(self.forbidden_tools),
            "expected_error_code": self.expected_error_code,
            "required_evidence": list(self.required_evidence),
            "expected_step_count": int(self.expected_step_count),
        }

    @classmethod
    def from_dict(cls, value):
        payload = dict(value or {})
        return cls(**payload)


@dataclass(frozen=True)
class RegressionCase:
    case_id: str
    version: str
    name: str
    input: dict
    expectation: TrajectoryExpectation
    source: dict = field(default_factory=dict)
    tags: tuple = ()

    def __post_init__(self):
        for key in ("case_id", "version", "name"):
            if not str(getattr(self, key) or "").strip():
                raise ValueError("regression_case_field_required:" + key)
        if not isinstance(self.input, dict):
            raise ValueError("regression_case_input_invalid")
        if not isinstance(self.expectation, TrajectoryExpectation):
            raise ValueError("regression_case_expectation_invalid")
        object.__setattr__(
            self,
            "tags",
            tuple(str(item) for item in self.tags if item),
        )

    def to_dict(self):
        return {
            "case_id": self.case_id,
            "version": self.version,
            "name": self.name,
            "input": dict(self.input),
            "expectation": self.expectation.to_dict(),
            "source": dict(self.source),
            "tags": list(self.tags),
        }

    @classmethod
    def from_dict(cls, value):
        payload = dict(value or {})
        payload["expectation"] = TrajectoryExpectation.from_dict(
            payload.get("expectation")
        )
        return cls(**payload)


@dataclass(frozen=True)
class RegressionManifest:
    manifest_id: str
    version: str
    cases: tuple
    manifest_hash: str = ""

    def __post_init__(self):
        for key in ("manifest_id", "version"):
            if not str(getattr(self, key) or "").strip():
                raise ValueError("manifest_field_required:" + key)
        if not self.cases:
            raise ValueError("manifest_cases_required")
        ids = [case.case_id for case in self.cases]
        if len(ids) != len(set(ids)):
            raise ValueError("manifest_case_id_duplicate")

    def calculated_hash(self):
        return stable_hash({
            "manifest_id": self.manifest_id,
            "version": self.version,
            "cases": [case.to_dict() for case in self.cases],
        })

    def verify(self):
        return bool(self.manifest_hash) and (
            self.manifest_hash == self.calculated_hash()
        )

    def to_dict(self):
        return {
            "manifest_id": self.manifest_id,
            "version": self.version,
            "manifest_hash": self.manifest_hash,
            "cases": [case.to_dict() for case in self.cases],
        }

    @classmethod
    def build(cls, manifest_id, version, cases):
        rows = tuple(
            item if isinstance(item, RegressionCase)
            else RegressionCase.from_dict(item)
            for item in cases
        )
        draft = cls(
            manifest_id=str(manifest_id),
            version=str(version),
            cases=rows,
        )
        return cls(
            manifest_id=draft.manifest_id,
            version=draft.version,
            cases=draft.cases,
            manifest_hash=draft.calculated_hash(),
        )

    @classmethod
    def load(cls, path):
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        manifest = cls(
            manifest_id=str(payload.get("manifest_id") or ""),
            version=str(payload.get("version") or ""),
            cases=tuple(
                RegressionCase.from_dict(item)
                for item in payload.get("cases") or ()
            ),
            manifest_hash=str(payload.get("manifest_hash") or ""),
        )
        if not manifest.verify():
            raise ValueError("manifest_hash_mismatch")
        return manifest


__all__ = [
    "OUTCOME_LABELS",
    "RegressionCase",
    "RegressionManifest",
    "TrajectoryExpectation",
]
