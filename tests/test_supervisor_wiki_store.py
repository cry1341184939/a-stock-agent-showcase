from __future__ import annotations

import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = ROOT / "agent-workspace"
if str(WORKSPACE) not in sys.path:
    sys.path.insert(0, str(WORKSPACE))

from harness.supervisor.wiki_store import WikiCandidateStore


class WikiStoreTests(unittest.TestCase):
    def proposal(self):
        return {
            "title": "机器人题材周期",
            "body": "机器人题材处于观察阶段。",
            "citations": [{
                "source_id": "research/knowledge.db:videos",
                "content_sha256": "abc123",
                "observed_at": "2026-11-21T10:00:00+08:00",
            }],
            "event_at": "2026-11-21T09:00:00+08:00",
            "valid_until": "2026-11-22T15:00:00+08:00",
        }

    def test_candidate_versions_are_append_only(self):
        with TemporaryDirectory() as temp:
            store = WikiCandidateStore(Path(temp))
            first = store.propose("robot-cycle", self.proposal())
            second = store.propose("robot-cycle", self.proposal())
            self.assertEqual(first["version"], 1)
            self.assertEqual(second["version"], 2)
            self.assertEqual(
                store.load("robot-cycle", 1)["body"],
                "机器人题材处于观察阶段。",
            )

    def test_missing_citation_is_rejected(self):
        with TemporaryDirectory() as temp:
            store = WikiCandidateStore(Path(temp))
            item = self.proposal()
            item["citations"] = []
            with self.assertRaisesRegex(ValueError, "citation_required"):
                store.propose("robot-cycle", item)


if __name__ == "__main__":
    unittest.main()
