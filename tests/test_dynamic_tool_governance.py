from __future__ import annotations

import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = ROOT / "agent-workspace"
if str(WORKSPACE) not in sys.path:
    sys.path.insert(0, str(WORKSPACE))

from harness.supervisor.tool_governance import (
    ToolCard,
    ToolGovernanceCatalog,
)


def card(
    tool_id,
    version="1.0.0",
    tags=(),
    task_types=(),
    lifecycle="active",
    input_schema=None,
    output_schema=None,
):
    return ToolCard(
        tool_id=tool_id,
        version=version,
        description="工具 " + tool_id,
        tags=tuple(tags),
        task_types=tuple(task_types),
        input_schema=input_schema or {
            "type": "object",
            "required": ["query"],
            "properties": {"query": {"type": "string"}},
        },
        output_schema=output_schema or {"type": "object"},
        risk_class="read_only",
        resource_domains=("workspace",),
        capabilities=("workspace.read",),
        lifecycle=lifecycle,
        provider_id="internal",
    )


class ToolSelectionTests(unittest.TestCase):
    def test_top3_recall_is_deterministic_and_never_grants_permission(self):
        catalog = ToolGovernanceCatalog()
        catalog.register(card(
            "workspace.snapshot.read",
            tags=("workspace", "holdings"),
            task_types=("operations_readonly",),
        ))
        catalog.register(card(
            "database.health.read",
            tags=("database", "health"),
            task_types=("operations_readonly",),
        ))
        catalog.register(card(
            "research.snapshot.read",
            tags=("research", "evidence"),
            task_types=("research_review",),
        ))
        catalog.register(card(
            "ledger.write",
            tags=("ledger", "write"),
            task_types=("operations_readonly",),
        ))

        selected = catalog.select(
            task_type="operations_readonly",
            task_description="检查工作台持仓和数据库健康",
            task_tags=("workspace", "database"),
            allowed_tools=(
                "workspace.snapshot.read",
                "database.health.read",
                "research.snapshot.read",
            ),
            top_k=3,
        )

        names = [item["tool_id"] for item in selected["items"]]
        self.assertEqual(names[:2], [
            "database.health.read",
            "workspace.snapshot.read",
        ])
        self.assertNotIn("ledger.write", names)
        self.assertTrue(selected["permission_narrowed_only"])
        self.assertEqual(selected["allowed_scope_count"], 3)

    def test_deprecated_and_retired_tools_are_not_recalled_by_default(self):
        catalog = ToolGovernanceCatalog()
        catalog.register(card(
            "old.read",
            lifecycle="deprecated",
            tags=("workspace",),
        ))
        catalog.register(card(
            "gone.read",
            lifecycle="retired",
            tags=("workspace",),
        ))
        active = catalog.select(
            task_type="operations_readonly",
            task_description="workspace",
            allowed_tools=("old.read", "gone.read"),
        )
        explicit = catalog.select(
            task_type="operations_readonly",
            task_description="workspace",
            allowed_tools=("old.read", "gone.read"),
            include_deprecated=True,
        )

        self.assertEqual(active["items"], [])
        self.assertEqual(
            [item["tool_id"] for item in explicit["items"]],
            ["old.read"],
        )


class ToolSchemaGovernanceTests(unittest.TestCase):
    def test_schema_hash_drift_and_unknown_version_fail_closed(self):
        catalog = ToolGovernanceCatalog()
        current = card("workspace.snapshot.read")
        catalog.register(current)
        expected_hash = current.schema_hash()

        valid = catalog.validate_invocation(
            "workspace.snapshot.read",
            version="1.0.0",
            arguments={"query": "持仓"},
            expected_schema_hash=expected_hash,
        )
        drifted = catalog.validate_invocation(
            "workspace.snapshot.read",
            version="1.0.0",
            arguments={"query": "持仓"},
            expected_schema_hash="different",
        )
        unknown_version = catalog.validate_invocation(
            "workspace.snapshot.read",
            version="2.0.0",
            arguments={"query": "持仓"},
        )

        self.assertTrue(valid["ok"])
        self.assertEqual(drifted["error_code"], "schema_hash_drift")
        self.assertEqual(unknown_version["error_code"], "tool_version_unknown")

    def test_invalid_arguments_and_unknown_tool_are_denied(self):
        catalog = ToolGovernanceCatalog()
        catalog.register(card("workspace.snapshot.read"))
        missing_required = catalog.validate_invocation(
            "workspace.snapshot.read",
            version="1.0.0",
            arguments={},
        )
        unknown = catalog.validate_invocation(
            "unknown.tool",
            version="1.0.0",
            arguments={},
        )
        self.assertFalse(missing_required["ok"])
        self.assertEqual(missing_required["error_code"], "input_schema_invalid")
        self.assertFalse(unknown["ok"])
        self.assertEqual(unknown["error_code"], "tool_unknown")

    def test_catalog_drift_report_detects_schema_change_and_lifecycle(self):
        catalog = ToolGovernanceCatalog()
        catalog.register(card("workspace.snapshot.read"))
        observed = [
            card(
                "workspace.snapshot.read",
                input_schema={
                    "type": "object",
                    "required": ["scope"],
                    "properties": {"scope": {"type": "string"}},
                },
            ).to_dict(),
            card("new.read").to_dict(),
        ]
        report = catalog.compare_observed(observed)
        self.assertFalse(report["clean"])
        self.assertEqual(
            report["schema_changed"][0]["tool_id"],
            "workspace.snapshot.read",
        )
        self.assertEqual(
            report["new_tools"][0]["tool_id"],
            "new.read",
        )

    def test_result_normalization_uses_versioned_contract(self):
        catalog = ToolGovernanceCatalog()
        catalog.register(card(
            "workspace.snapshot.read",
            output_schema={
                "type": "object",
                "required": ["ok"],
                "properties": {"ok": {"type": "boolean"}},
            },
        ))
        result = catalog.normalize_result(
            "workspace.snapshot.read",
            version="1.0.0",
            value={"ok": True, "positions": 2},
        )
        invalid = catalog.normalize_result(
            "workspace.snapshot.read",
            version="1.0.0",
            value={"positions": 2},
        )
        self.assertTrue(result["ok"])
        self.assertEqual(
            result["normalizer_version"],
            "1",
        )
        self.assertFalse(invalid["ok"])
        self.assertEqual(
            invalid["error_code"],
            "output_schema_invalid",
        )


if __name__ == "__main__":
    unittest.main()
