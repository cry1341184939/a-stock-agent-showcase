from __future__ import annotations

from datetime import datetime

from harness.contracts import stable_hash

from .wiki_store import WikiCandidateStore


def _timestamp():
    return datetime.now().astimezone().isoformat(timespec="seconds")


class DataSnapshotRuntime:
    def __init__(self, reader):
        self.reader = reader

    def run(self, agent_id, contract):
        now = _timestamp()
        yield {
            "agent_id": agent_id,
            "stage": "data_snapshot",
            "current_step": "读取登记数据快照",
            "progress_signature": "knowledge:data_snapshot",
            "heartbeat_at": now,
            "last_progress_at": now,
        }
        try:
            snapshot = dict(
                self.reader(contract.get("inputs") or {}) or {}
            )
            required = (
                "snapshot_id",
                "query_id",
                "source_id",
                "rows",
                "missing_fields",
            )
            missing = [
                field for field in required
                if field not in snapshot
            ]
            if missing:
                raise ValueError(
                    "snapshot_missing_field:" + missing[0]
                )
        except Exception as exc:
            yield {
                "agent_id": agent_id,
                "error": {
                    "code": "data_snapshot_failed",
                    "message": str(exc)[:160],
                },
                "heartbeat_at": _timestamp(),
                "last_progress_at": _timestamp(),
            }
            return
        now = _timestamp()
        yield {
            "agent_id": agent_id,
            "stage": "completed",
            "current_step": "数据快照准备完成",
            "progress_signature": "completed",
            "heartbeat_at": now,
            "last_progress_at": now,
            "result": {
                "status": "succeeded",
                "summary": "读取{}行固定快照".format(
                    len(snapshot.get("rows") or [])
                ),
                "artifact_type": "data_snapshot",
                "artifact_content": snapshot,
                "evidence_refs": [
                    str(snapshot.get("source_id") or ""),
                ],
            },
        }


class KnowledgeCandidateRuntime:
    def __init__(self, wiki_root):
        self.store = WikiCandidateStore(wiki_root)

    def run(self, agent_id, contract):
        inputs = contract.get("inputs") or {}
        upstream = contract.get("upstream") or {}
        evidence = upstream.get("evidence") or {}
        snapshot = upstream.get("snapshot") or {}
        evidence_content = evidence.get("artifact_content") or {}
        snapshot_content = snapshot.get("artifact_content") or {}
        evidence_artifact_id = (
            (evidence.get("artifact") or {}).get("artifact_id") or ""
        )
        snapshot_artifact_id = (
            (snapshot.get("artifact") or {}).get("artifact_id") or ""
        )
        if not evidence_content or not snapshot_content:
            yield {
                "agent_id": agent_id,
                "error": {
                    "code": "knowledge_upstream_required",
                    "message": "知识候选需要证据和数据快照",
                },
                "heartbeat_at": _timestamp(),
                "last_progress_at": _timestamp(),
            }
            return
        now = _timestamp()
        yield {
            "agent_id": agent_id,
            "stage": "knowledge_candidate",
            "current_step": "组织带引用的Wiki候选",
            "progress_signature": "knowledge:candidate",
            "heartbeat_at": now,
            "last_progress_at": now,
        }
        page_id = str(inputs.get("page_id") or "research-latest")
        evidence_hash = stable_hash(evidence_content)
        snapshot_hash = (
            snapshot_content.get("source_hash")
            or stable_hash(snapshot_content)
        )
        citations = [
            {
                "source_id": "artifact:" + evidence_artifact_id,
                "content_sha256": evidence_hash,
                "observed_at": str(
                    (snapshot.get("artifact") or {}).get(
                        "observed_at",
                        "unknown",
                    )
                ),
            },
            {
                "source_id": "artifact:" + snapshot_artifact_id,
                "content_sha256": snapshot_hash,
                "observed_at": str(
                    (snapshot.get("artifact") or {}).get(
                        "observed_at",
                        "unknown",
                    )
                ),
            },
        ]
        citations = [
            item for item in citations
            if item["source_id"] != "artifact:"
        ]
        if not citations:
            yield {
                "agent_id": agent_id,
                "error": {
                    "code": "knowledge_citation_required",
                    "message": "知识候选缺少Artifact引用",
                },
                "heartbeat_at": _timestamp(),
                "last_progress_at": _timestamp(),
            }
            return
        proposal = {
            "title": str(
                inputs.get("page_title")
                or "抖音龙头证据候选"
            ),
            "body": (
                "批次{}包含{}个视频，唯一映射股票{}只；"
                "数据快照{}共{}行。当前仅形成观察知识包。"
            ).format(
                evidence_content.get("batch_id") or "未知",
                int(evidence_content.get("video_count") or 0),
                int(evidence_content.get("unique_stock_count") or 0),
                snapshot_content.get("snapshot_id") or "未知",
                int(snapshot_content.get("row_count") or 0),
            ),
            "citations": citations,
            "event_at": str(
                evidence_content.get("published_at")
                or "unknown"
            ),
            "observed_at": now,
            "recorded_at": now,
            "valid_until": str(
                snapshot_content.get("valid_until") or "unknown"
            ),
        }
        try:
            candidate = self.store.propose(page_id, proposal)
        except Exception as exc:
            yield {
                "agent_id": agent_id,
                "error": {
                    "code": "knowledge_candidate_failed",
                    "message": str(exc)[:160],
                },
                "heartbeat_at": _timestamp(),
                "last_progress_at": _timestamp(),
            }
            return
        now = _timestamp()
        yield {
            "agent_id": agent_id,
            "stage": "completed",
            "current_step": "Wiki候选生成完成",
            "progress_signature": "completed",
            "heartbeat_at": now,
            "last_progress_at": now,
            "result": {
                "status": "succeeded",
                "summary": "生成{}候选".format(page_id),
                "artifact_type": "knowledge_update_candidate",
                "artifact_content": candidate,
                "evidence_refs": [
                    item["source_id"] for item in citations
                ],
            },
        }


__all__ = ["DataSnapshotRuntime", "KnowledgeCandidateRuntime"]
