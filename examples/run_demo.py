from __future__ import annotations

import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parents[1]
for path in (ROOT, ROOT / "agent-workspace"):
    value = str(path)
    if value not in sys.path:
        sys.path.insert(0, value)

from harness.supervisor.engine import SupervisorEngine


def main():
    with TemporaryDirectory(prefix="a-stock-agent-demo-") as temp:
        engine = SupervisorEngine(Path(temp))
        run = engine.create_run(
            "success_v1",
            "public-showcase-success-v1",
        )
        result = engine.run_to_completion(run.run_id)
        snapshot = engine.snapshot(run.run_id)
        output = {
            "run_id": run.run_id,
            "goal": run.goal,
            "status": result.status,
            "execution_status": result.execution_status,
            "nodes": [
                {
                    "node_id": node["node_id"],
                    "status": node["execution_status"],
                }
                for node in snapshot["nodes"]
            ],
        }
        print(json.dumps(output, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
