from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = ROOT / "agent-workspace"
if str(WORKSPACE) not in sys.path:
    sys.path.insert(0, str(WORKSPACE))

from harness.rl.dataset import SupervisorSourceInventory, build_split_manifest
from harness.rl.tasks import TaskSuite


class DatasetTests(unittest.TestCase):
    def test_source_inventory_is_read_only_and_counts_runs(self):
        with TemporaryDirectory() as temp:
            runs = Path(temp) / "runs"
            events = Path(temp) / "events"
            runs.mkdir()
            events.mkdir()
            (runs / "run_1.json").write_text(
                json.dumps({
                    "run_id": "run_1",
                    "scenario_id": "operations_v1",
                    "status": "succeeded",
                    "nodes": [{
                        "execution_status": "succeeded",
                        "result": {"artifact_type": "operations_brief"},
                    }],
                }),
                encoding="utf-8",
            )
            (events / "run_1.jsonl").write_text(
                json.dumps({"kind": "run.succeeded"}) + "\n",
                encoding="utf-8",
            )
            inventory = SupervisorSourceInventory(Path(temp)).build()
            self.assertEqual(inventory["runs"], 1)
            self.assertEqual(inventory["nodes"], 1)
            self.assertEqual(inventory["artifacts"], 1)
            self.assertEqual(inventory["events"], 1)
            self.assertEqual(inventory["scenarios"]["operations_v1"], 1)

    def test_split_manifest_has_no_train_ood_leakage(self):
        manifest = build_split_manifest(TaskSuite(seed=3))
        train_families = set(manifest["families"]["train"])
        self.assertNotIn("ood_context", train_families)
        self.assertIn("ood_context", manifest["families"]["test"])
        self.assertEqual(manifest["counts"]["train"], len(TaskSuite(seed=3).train))


if __name__ == "__main__":
    unittest.main()
