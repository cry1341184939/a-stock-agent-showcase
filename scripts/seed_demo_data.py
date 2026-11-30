from __future__ import annotations

import json
import shutil
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "agent-workspace" / "harness" / "supervisor" / "demo"
TARGET = ROOT / "data" / "demo"


def main():
    TARGET.mkdir(parents=True, exist_ok=True)
    for folder in ("scenarios", "fixtures"):
        source = SOURCE / folder
        if not source.exists():
            continue
        target = TARGET / folder
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(source, target)
    manifest = {
        "kind": "synthetic_demo_data",
        "source": "agent-workspace/harness/supervisor/demo",
        "contains_personal_data": False,
    }
    (TARGET / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(TARGET)


if __name__ == "__main__":
    main()
