from __future__ import annotations

import json
import os
import re
from datetime import datetime
from pathlib import Path

from harness.contracts import stable_hash


EXPECTED_CONTRACT = "panel_hot_sector_ladder_view_v1"


def _safe_name(value):
    value = re.sub(r"[^A-Za-z0-9._-]+", "_", str(value or "panel"))
    return value[:100] or "panel"


class PanelAgentRuntime:
    """Creates a reviewed panel candidate without mutating the live panel."""

    def __init__(self, panel_reader=None, sandbox_root=None):
        self.panel_reader = panel_reader or (lambda: {})
        self.sandbox_root = Path(
            sandbox_root or "panel_sandbox"
        ).resolve()

    def _timestamp(self):
        return datetime.now().astimezone().isoformat(timespec="seconds")

    def _snapshot(self):
        value = self.panel_reader()
        if isinstance(value, dict) and "hotSectorLadder" in value:
            value = value.get("hotSectorLadder")
        return value if isinstance(value, dict) else {}

    def _validate(self, snapshot):
        if not snapshot or snapshot.get("available") is False:
            return "panel_snapshot_unavailable", "Panel快照不可用"
        if str(snapshot.get("contract_version") or "") != EXPECTED_CONTRACT:
            return "panel_contract_mismatch", "Panel快照契约版本不匹配"
        freshness = snapshot.get("freshness") or {}
        data_status = str(snapshot.get("data_status") or "").lower()
        freshness_status = str(
            freshness.get("status") or data_status
        ).lower()
        if data_status in {"stale", "expired"} or (
            freshness_status not in {"fresh", "ok", "current"}
        ):
            return "panel_snapshot_stale", "Panel快照已过期"
        if snapshot.get("errors"):
            return "panel_snapshot_invalid", "Panel快照包含错误"
        return "", ""

    def run(self, agent_id, contract):
        run_id = str(contract.get("run_id") or "panel")
        now = self._timestamp()
        yield {
            "agent_id": agent_id,
            "stage": "panel_candidate",
            "current_step": "检查Panel快照并生成候选",
            "progress_signature": "panel:candidate",
            "heartbeat_at": now,
            "last_progress_at": now,
        }
        try:
            snapshot = self._snapshot()
            error_code, error_message = self._validate(snapshot)
            if error_code:
                yield {
                    "agent_id": agent_id,
                    "error": {
                        "code": error_code,
                        "message": error_message,
                    },
                    "heartbeat_at": self._timestamp(),
                    "last_progress_at": self._timestamp(),
                }
                return
            content = {
                "snapshot_id": "panel_" + stable_hash(snapshot)[:16],
                "trade_date": str(snapshot.get("trade_date") or ""),
                "as_of": str(snapshot.get("as_of") or ""),
                "contract_version": EXPECTED_CONTRACT,
                "contract_status": str(
                    snapshot.get("contract_status") or "ok"
                ),
                "data_status": str(snapshot.get("data_status") or ""),
                "freshness": dict(snapshot.get("freshness") or {}),
                "source_file": str(snapshot.get("source_file") or ""),
                "counts": dict(snapshot.get("counts") or {}),
                "ladder_stages": list(
                    snapshot.get("ladder_stages") or []
                ),
                "branch_groups": list(
                    snapshot.get("branch_groups") or []
                ),
                "warnings": list(snapshot.get("warnings") or []),
                "missing_fields": [],
                "candidate_only": True,
                "not_a_live_update": True,
                "generated_at": self._timestamp(),
            }
            self.sandbox_root.mkdir(parents=True, exist_ok=True)
            path = self.sandbox_root / (
                _safe_name(run_id) + ".json"
            )
            temp = path.with_suffix(".json.tmp")
            temp.write_text(
                json.dumps(
                    content,
                    ensure_ascii=False,
                    indent=2,
                    sort_keys=True,
                )
                + "\n",
                encoding="utf-8",
            )
            os.replace(temp, path)
            content["sandbox_path"] = str(path)
        except Exception as exc:
            yield {
                "agent_id": agent_id,
                "error": {
                    "code": "panel_candidate_failed",
                    "message": "Panel候选生成失败:"
                    + type(exc).__name__,
                },
                "heartbeat_at": self._timestamp(),
                "last_progress_at": self._timestamp(),
            }
            return
        now = self._timestamp()
        yield {
            "agent_id": agent_id,
            "stage": "completed",
            "current_step": "Panel候选完成",
            "progress_signature": "completed",
            "heartbeat_at": now,
            "last_progress_at": now,
            "result": {
                "status": "succeeded",
                "summary": "已生成Panel候选，尚未应用到生产面板",
                "artifact_type": "panel_update_candidate",
                "artifact_content": content,
                "evidence_refs": [
                    "panel:" + str(content["snapshot_id"]),
                ],
            },
        }


__all__ = ["EXPECTED_CONTRACT", "PanelAgentRuntime"]
