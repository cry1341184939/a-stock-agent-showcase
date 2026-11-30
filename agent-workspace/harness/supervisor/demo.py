from __future__ import annotations

import json
from pathlib import Path


DEMO_ROOT = Path(__file__).resolve().parent / "demo"


def scenario_paths():
    return sorted((DEMO_ROOT / "scenarios").glob("*.json"))


def load_scenario(scenario_id):
    path = DEMO_ROOT / "scenarios" / (str(scenario_id) + ".json")
    if not path.exists():
        raise KeyError("scenario_not_found")
    return json.loads(path.read_text(encoding="utf-8"))


def list_scenarios():
    items = []
    for path in scenario_paths():
        payload = load_scenario(path.stem)
        items.append({
            "id": payload["scenario_id"],
            "title": payload["title"],
            "goal": payload["goal"],
        })
    return items


__all__ = ["DEMO_ROOT", "load_scenario", "list_scenarios"]
