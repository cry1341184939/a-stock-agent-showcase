from __future__ import annotations

import json
import os
import re
from pathlib import Path

from harness.contracts import canonical_json, stable_hash


PAGE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,80}$")


class WikiCandidateStore:
    def __init__(self, root):
        self.root = Path(root).resolve() / "candidates"
        self.root.mkdir(parents=True, exist_ok=True)

    def _page_dir(self, page_id):
        value = str(page_id or "")
        if not PAGE_ID_RE.fullmatch(value):
            raise ValueError("invalid_page_id")
        return self.root / value

    def propose(self, page_id, proposal):
        proposal = dict(proposal or {})
        page_dir = self._page_dir(page_id)
        page_dir.mkdir(parents=True, exist_ok=True)
        title = str(proposal.get("title") or "").strip()
        body = str(proposal.get("body") or "").strip()
        if not title or not body:
            raise ValueError("title_and_body_required")
        citations = list(proposal.get("citations") or [])
        if not citations or not all(
            item.get("source_id") and item.get("content_sha256")
            for item in citations
        ):
            raise ValueError("citation_required")
        version = 1
        while True:
            path = page_dir / ("v{:04d}.json".format(version))
            payload = {
                "page_id": page_id,
                "version": version,
                "title": title,
                "body": body,
                "citations": citations,
                "event_at": str(
                    proposal.get("event_at") or "unknown"
                ),
                "observed_at": str(
                    proposal.get("observed_at") or "unknown"
                ),
                "recorded_at": str(
                    proposal.get("recorded_at") or "unknown"
                ),
                "valid_until": str(
                    proposal.get("valid_until") or "unknown"
                ),
                "trust_level": "model_candidate",
                "status": "candidate",
            }
            payload["content_sha256"] = stable_hash(payload)
            try:
                descriptor = os.open(
                    path,
                    os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                )
            except FileExistsError:
                version += 1
                continue
            with os.fdopen(
                descriptor,
                "w",
                encoding="utf-8",
                newline="\n",
            ) as handle:
                handle.write(canonical_json(payload))
            return payload

    def load(self, page_id, version):
        page_dir = self._page_dir(page_id)
        path = page_dir / ("v{:04d}.json".format(int(version)))
        return json.loads(path.read_text(encoding="utf-8"))

    def list_versions(self, page_id):
        page_dir = self._page_dir(page_id)
        return [
            json.loads(path.read_text(encoding="utf-8"))
            for path in sorted(page_dir.glob("v*.json"))
        ]


__all__ = ["WikiCandidateStore"]
