from __future__ import annotations

import json
from collections import Counter
from pathlib import Path


class SupervisorSourceInventory:
    def __init__(self, root):
        self.root = Path(root)

    def build(self):
        runs = []
        for path in sorted((self.root / "runs").glob("*.json")):
            try:
                runs.append(json.loads(path.read_text(encoding="utf-8")))
            except Exception:
                continue
        events = 0
        for path in (self.root / "events").glob("*.jsonl"):
            try:
                events += len([
                    line for line in path.read_text(encoding="utf-8").splitlines()
                    if line.strip()
                ])
            except Exception:
                continue
        nodes = [
            node
            for run in runs
            for node in (run.get("nodes") or [])
            if isinstance(node, dict)
        ]
        artifacts = sum(
            1 for node in nodes
            if isinstance(node.get("result"), dict)
            and node["result"].get("artifact_type")
        )
        return {
            "runs": len(runs),
            "nodes": len(nodes),
            "artifacts": artifacts,
            "events": events,
            "statuses": dict(Counter(
                str(run.get("status") or "unknown") for run in runs
            )),
            "scenarios": dict(Counter(
                str(run.get("scenario_id") or "unknown") for run in runs
            )),
            "source_root": str(self.root),
            "read_only": True,
        }


def build_split_manifest(suite):
    splits = {}
    for split in ("train", "validation", "test"):
        items = [
            task for task in suite.tasks
            if task.split == split
        ]
        splits[split] = {
            "count": len(items),
            "task_ids": [task.task_id for task in items],
            "families": sorted({task.family for task in items}),
        }
    return {
        "version": "agentic-rl-split-v1",
        "seed": suite.seed,
        "counts": {
            key: value["count"] for key, value in splits.items()
        },
        "families": {
            key: value["families"] for key, value in splits.items()
        },
        "splits": splits,
    }


__all__ = [
    "SupervisorSourceInventory",
    "build_split_manifest",
]
