from __future__ import annotations

import json
import os
import uuid
from datetime import datetime
from pathlib import Path

from harness.contracts import canonical_json, stable_hash

from .artifact_schemas import (
    normalize_time,
    schema_id_for,
    validate_artifact_content,
    validate_trust_level,
)
from .display_times import build_display_times
from .redaction import contains_secret


class ArtifactStore:
    def __init__(self, root):
        self.root = Path(root)
        self.objects = self.root / "objects"
        self.manifests = self.root / "manifests"
        self.objects.mkdir(parents=True, exist_ok=True)
        self.manifests.mkdir(parents=True, exist_ok=True)

    def publish(
        self,
        artifact_type,
        producer_agent,
        producer_run,
        content,
        evidence_refs=None,
        permissions=None,
        trust_level="model_candidate",
        event_at="",
        observed_at="",
        recorded_at="",
        valid_until="",
        source_refs=None,
        missing_fields=None,
        conflicts=None,
        release_id="",
        last_verified_at="",
        verification_state="unverified",
    ):
        validate_artifact_content(artifact_type, content)
        trust_level = validate_trust_level(trust_level)
        if contains_secret(content):
            raise ValueError("sensitive_artifact_content")
        content_hash = stable_hash(content)
        object_path = self.objects / (content_hash + ".json")
        if not object_path.exists():
            temp = object_path.with_suffix(".json.tmp")
            temp.write_text(canonical_json(content), encoding="utf-8")
            os.replace(temp, object_path)
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        manifest = {
            "artifact_id": "artifact_" + uuid.uuid4().hex,
            "artifact_type": artifact_type,
            "schema_version": 1,
            "schema_id": schema_id_for(artifact_type),
            "producer_agent": producer_agent,
            "producer_run": producer_run,
            "content_hash": content_hash,
            "created_at": now,
            "evidence_refs": list(evidence_refs or []),
            "permissions": list(permissions or ["demo.read"]),
            "status": "candidate",
            "trust_level": trust_level,
            "event_at": normalize_time(event_at),
            "observed_at": normalize_time(observed_at or now),
            "recorded_at": normalize_time(recorded_at or now),
            "valid_until": normalize_time(valid_until),
            "release_id": str(release_id or ""),
            "last_verified_at": normalize_time(last_verified_at),
            "verification_state": str(
                verification_state or "unverified"
            ),
            "privacy_scan": "passed",
            "display_times": build_display_times(
                now_at=now,
                snapshot_at=observed_at or now,
                last_written_at=recorded_at or now,
                last_verified_at=last_verified_at,
            ),
            "source_refs": list(source_refs or []),
            "missing_fields": list(missing_fields or []),
            "conflicts": list(conflicts or []),
        }
        path = self.manifests / (manifest["artifact_id"] + ".json")
        path.write_text(canonical_json(manifest), encoding="utf-8")
        return manifest

    def read(self, artifact_id):
        manifest = json.loads(
            (self.manifests / (artifact_id + ".json")).read_text(
                encoding="utf-8"
            )
        )
        object_path = self.objects / (manifest["content_hash"] + ".json")
        content = json.loads(object_path.read_text(encoding="utf-8"))
        if stable_hash(content) != manifest["content_hash"]:
            raise ValueError("artifact_hash_mismatch")
        return {"manifest": manifest, "content": content}


__all__ = ["ArtifactStore"]
