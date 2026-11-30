from __future__ import annotations

import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = ROOT / "agent-workspace"
if str(WORKSPACE) not in sys.path:
    sys.path.insert(0, str(WORKSPACE))

from harness.contracts import canonical_json
from harness.supervisor.context_engineering import (
    ContextAssembler,
    ContextCallRegistry,
    ContextCompressor,
)


class ContextCompressorTests(unittest.TestCase):
    def test_large_tool_output_is_bounded_and_keeps_reference(self):
        compressor = ContextCompressor(
            max_string_chars=20,
            max_list_items=2,
        )
        summary = compressor.summarize_observation({
            "observation_id": "obs_1",
            "tool_name": "workspace.snapshot.read",
            "status": "succeeded",
            "output": {
                "positions": [1, 2, 3, 4],
                "detail": "x" * 100,
            },
        })

        self.assertEqual(summary["observation_id"], "obs_1")
        self.assertTrue(
            summary["summary_ref"].startswith("observation:obs_1")
        )
        self.assertEqual(len(summary["output"]["positions"]), 2)
        self.assertLessEqual(len(summary["output"]["detail"]), 20)
        self.assertEqual(summary["omitted"]["list_items"], 2)
        self.assertGreater(summary["omitted"]["string_chars"], 0)
        self.assertEqual(len(summary["output_hash"]), 64)


class ContextCallRegistryTests(unittest.TestCase):
    def test_equivalent_arguments_have_same_fingerprint(self):
        registry = ContextCallRegistry()
        first = registry.fingerprint(
            "tool.a",
            {"b": " 2 ", "a": " 1 "},
            "workspace",
            "profile",
        )
        second = registry.fingerprint(
            "tool.a",
            {"a": "1", "b": "2"},
            "workspace",
            "profile",
        )
        different_scope = registry.fingerprint(
            "tool.a",
            {"a": "1", "b": "2"},
            "workspace",
            "other-profile",
        )

        self.assertEqual(first, second)
        self.assertNotEqual(first, different_scope)
        self.assertEqual(len(first), 64)

    def test_only_successful_observations_are_reusable(self):
        registry = ContextCallRegistry()
        fingerprint = registry.fingerprint("tool.a", {"a": 1})
        registry.remember_success(
            fingerprint,
            {
                "observation_id": "obs_failed",
                "status": "failed",
                "output": {"ok": False},
            },
        )
        registry.remember_success(
            fingerprint,
            {
                "observation_id": "obs_unknown",
                "status": "unknown",
                "output": {"ok": False},
            },
        )
        self.assertIsNone(registry.cached_success(fingerprint))

        registry.remember_success(
            fingerprint,
            {
                "observation_id": "obs_ok",
                "status": "succeeded",
                "output": {"ok": True, "value": 1},
            },
        )
        cached = registry.cached_success(fingerprint)
        self.assertIsNotNone(cached)
        self.assertEqual(cached["observation_id"], "obs_ok")


class ContextAssemblerTests(unittest.TestCase):
    def test_only_successful_or_reused_observations_produce_evidence(self):
        assembler = ContextAssembler()
        evidence = assembler.evidence_refs([
            {
                "observation_id": "obs_failed",
                "tool_name": "tool.a",
                "status": "failed",
                "evidence_ids": ["failed_evidence"],
            },
            {
                "observation_id": "obs_reused",
                "tool_name": "tool.a",
                "status": "reused",
                "evidence_ids": ["reused_evidence"],
            },
        ])

        self.assertEqual(
            [item["evidence_id"] for item in evidence],
            ["reused_evidence"],
        )

    def test_assembler_builds_four_partitions_and_respects_budget(self):
        assembler = ContextAssembler(max_context_chars=2000)
        context = assembler.build(
            constraints={
                "goal": "check",
                "allowed_tools": ["tool.a"],
            },
            task_state={
                "step": 2,
                "evidence_ids": [],
            },
            trajectory=[
                {
                    "observation_id": "obs_1",
                    "tool_name": "tool.a",
                    "status": "succeeded",
                    "output": {"detail": "x" * 1500},
                }
            ],
            evidence=[
                {
                    "evidence_id": "workspace_snapshot",
                    "observation_id": "obs_1",
                }
            ],
            initial_context={"large": "y" * 5000},
        )

        self.assertEqual(context["constraints"]["goal"], "check")
        self.assertIn("task_state", context)
        self.assertIn("recent_trajectory", context)
        self.assertIn("retrieved_evidence", context)
        self.assertEqual(
            context["observations"],
            context["recent_trajectory"],
        )
        self.assertLessEqual(
            context["context_metrics"]["chars_after"],
            2000,
        )
        self.assertLessEqual(
            len(canonical_json(context)),
            2000,
        )
        self.assertGreater(
            context["context_metrics"]["chars_before"],
            context["context_metrics"]["chars_after"],
        )


if __name__ == "__main__":
    unittest.main()
