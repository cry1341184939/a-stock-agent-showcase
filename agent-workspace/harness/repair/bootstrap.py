from __future__ import annotations

import uuid
from datetime import datetime, timedelta

from .contracts import freeze_bundle


class ServiceRestartBootstrap:
    """模型不可用时生成有限的Green服务重启候选。"""

    def build(self, incident):
        scope = str(incident.get("scope") or "")
        symptom = str(incident.get("symptom") or "").casefold()
        if not scope.startswith("service:"):
            return None
        if not any(
            token in symptom
            for token in ("down", "unavailable", "health", "失败", "退出")
        ):
            return None
        service_id = scope.split(":", 1)[1].strip() or "agent_backend"
        now = datetime.now().astimezone()
        bundle = {
            "schema_version": 1,
            "repair_bundle_id": "bundle_" + uuid.uuid4().hex,
            "incident_id": str(incident.get("incident_id") or ""),
            "release_id": "repair-v1",
            "risk_class": "green",
            "affected_resources": [{
                "resource_type": "service",
                "resource_id": service_id,
                "domain": scope,
            }],
            "root_cause": {
                "status": "probable",
                "summary": "确定性探针显示服务不可用",
                "evidence_refs": [
                    str(item.get("observation_id") or "")
                    for item in incident.get("evidence") or []
                ],
            },
            "reproduction": {
                "script": "",
                "arguments": [],
                "expected_failure": {"service": "down"},
                "observed_failure": {"service": "down"},
            },
            "change_set": {
                "file_changes": [],
                "generated_scripts": [],
                "service_actions": [{
                    "action": "service.restart",
                    "service_id": service_id,
                }],
            },
            "execution_steps": [{
                "step_id": "restart_service",
                "action": "service.restart",
                "arguments": [service_id],
                "declared_writes": [],
                "timeout_seconds": 60,
            }],
            "verification_plan": [{
                "step_id": "check_service",
                "action": "command.run",
                "arguments": ["service.health", service_id],
            }],
            "rollback_plan": [{
                "step_id": "rollback_noop",
                "action": "rollback.service",
                "arguments": [service_id],
            }],
            "preconditions": [{
                "type": "service.not_running",
                "service_id": service_id,
            }],
            "abort_conditions": ["precondition_changed"],
            "approval_requirements": {
                "exact_action_id": True,
                "expires_minutes": 15,
            },
            "created_at": now.isoformat(timespec="seconds"),
            "expires_at": (
                now + timedelta(minutes=15)
            ).isoformat(timespec="seconds"),
        }
        return freeze_bundle(bundle)


__all__ = ["ServiceRestartBootstrap"]
