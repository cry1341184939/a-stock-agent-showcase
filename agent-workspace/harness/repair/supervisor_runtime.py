from __future__ import annotations

from datetime import datetime

from .agent_runtime import RepairAgentRuntime


def _timestamp():
    return datetime.now().astimezone().isoformat(timespec="seconds")


class _UnavailablePlanner:
    def __call__(self, context):
        return {
            "ok": False,
            "decision": "stop",
            "tool_calls": [],
            "bundle_draft": None,
            "error_code": "repair_agent_unavailable",
        }


class _EmptyRepairTools:
    allowed_tools = set()

    def invoke(self, tool_call):
        return {
            "tool_name": str(tool_call.get("tool_name") or ""),
            "ok": False,
            "status": "denied",
            "error": "tool_not_allowed",
            "output": {},
        }


class _UnavailableVerifier:
    def verify(self, bundle, context):
        return {
            "schema_version": 1,
            "verification_id": "verify_unavailable",
            "bundle_sha256": str(bundle.get("bundle_sha256") or ""),
            "verdict": "reject",
            "checks": [],
            "results": [],
            "failures": ["repair_verifier_unavailable"],
            "counterexamples": [],
            "verified_at": _timestamp(),
        }


def _advance(store, incident_id, statuses):
    incident = store.get_incident(incident_id)
    for status in statuses:
        if incident.get("status") == status:
            continue
        try:
            incident = store.transition(incident_id, status)
        except ValueError:
            incident = store.get_incident(incident_id)
    return incident


class RepairAgentNodeRuntime:
    def __init__(
        self,
        store,
        planner=None,
        tools=None,
        knowledge_reader=None,
        max_rounds=8,
        max_calls=40,
    ):
        self.store = store
        self.runtime = RepairAgentRuntime(
            planner=planner or _UnavailablePlanner(),
            tools=tools or _EmptyRepairTools(),
            knowledge_reader=knowledge_reader,
            max_rounds=max_rounds,
            max_calls=max_calls,
        )

    def run(self, agent_id, contract):
        inputs = contract.get("inputs") or {}
        incident_id = str(inputs.get("incident_id") or "")
        now = _timestamp()
        yield {
            "agent_id": agent_id,
            "stage": "repair_diagnosis",
            "current_step": "读取Incident并执行只读诊断",
            "progress_signature": "repair:diagnosis",
            "heartbeat_at": now,
            "last_progress_at": now,
        }
        try:
            if not incident_id:
                raise ValueError("incident_id_required")
            incident = self.store.get_incident(incident_id)
            if incident["status"] in {"pending", "acknowledged"}:
                _advance(
                    self.store,
                    incident_id,
                    ("acknowledged", "diagnosing"),
                )
                incident = self.store.get_incident(incident_id)
            context = {
                "incident": incident,
                "observations": self.store.list_observations()[:50],
                "allowed_tools": sorted(
                    getattr(self.runtime.tools, "allowed_tools", ())
                ),
            }
            result = self.runtime.run(context)
            for tool_call in result.get("tool_calls") or []:
                if isinstance(tool_call, dict):
                    self.store.record_tool_call(
                        incident_id,
                        tool_call,
                    )
            if result.get("status") != "succeeded":
                if incident.get("status") == "diagnosing":
                    self.store.transition(incident_id, "failed")
                yield {
                    "agent_id": agent_id,
                    "error": {
                        "code": str(
                            result.get("error_code")
                            or "repair_diagnosis_failed"
                        ),
                        "message": str(
                            result.get("error_message")
                            or "Repair Agent未生成维修包"
                        )[:160],
                    },
                    "heartbeat_at": _timestamp(),
                    "last_progress_at": _timestamp(),
                }
                return
            bundle = result["artifact_content"]["bundle"]
            self.store.save_bundle(bundle)
            if incident.get("status") == "diagnosing":
                self.store.transition(incident_id, "planned")
        except Exception as exc:
            yield {
                "agent_id": agent_id,
                "error": {
                    "code": "repair_diagnosis_failed",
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
            "current_step": "维修候选生成完成",
            "progress_signature": "completed",
            "heartbeat_at": now,
            "last_progress_at": now,
            "result": {
                "status": "succeeded",
                "summary": result.get("summary") or "生成维修候选",
                "artifact_type": "repair_plan",
                "artifact_content": result["artifact_content"],
                "evidence_refs": result["artifact_content"].get(
                    "evidence_refs"
                )
                or [],
            },
        }


class RepairVerificationNodeRuntime:
    def __init__(self, store, verifier=None):
        self.store = store
        self.verifier = verifier or _UnavailableVerifier()

    def run(self, agent_id, contract):
        upstream = contract.get("upstream") or {}
        diagnosis = upstream.get("diagnosis") or {}
        content = diagnosis.get("artifact_content") or {}
        bundle = content.get("bundle") or {}
        incident_id = str(bundle.get("incident_id") or "")
        now = _timestamp()
        yield {
            "agent_id": agent_id,
            "stage": "repair_verification",
            "current_step": "独立复现和验收维修包",
            "progress_signature": "repair:verify",
            "heartbeat_at": now,
            "last_progress_at": now,
        }
        try:
            if not bundle or not incident_id:
                raise ValueError("repair_bundle_required")
            incident = self.store.get_incident(incident_id)
            report = self.verifier.verify(
                bundle,
                {
                    "incident": incident,
                    "diagnosis": content,
                },
            )
            self.store.save_verification(report)
            verdict = str(report.get("verdict") or "")
            if verdict == "pass":
                _advance(
                    self.store,
                    incident_id,
                    ("verified", "waiting_confirmation"),
                )
            elif verdict == "unstable":
                self.store.transition(incident_id, "unstable")
            elif verdict == "reject":
                self.store.transition(incident_id, "rejected")
        except Exception as exc:
            yield {
                "agent_id": agent_id,
                "error": {
                    "code": "repair_verification_failed",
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
            "current_step": "维修包独立验收完成",
            "progress_signature": "completed",
            "heartbeat_at": now,
            "last_progress_at": now,
            "result": {
                "status": "succeeded",
                "summary": "验收结论：" + str(report.get("verdict") or ""),
                "artifact_type": "repair_verification_report",
                "artifact_content": report,
                "evidence_refs": [str(bundle.get("bundle_sha256") or "")],
            },
        }


class RepairSummaryRuntime:
    def run(self, agent_id, contract):
        upstream = contract.get("upstream") or {}
        diagnosis = upstream.get("diagnosis") or {}
        verification = upstream.get("verification") or {}
        content = diagnosis.get("artifact_content") or {}
        report = verification.get("artifact_content") or {}
        if report.get("verdict") != "pass":
            yield {
                "agent_id": agent_id,
                "error": {
                    "code": "repair_verification_failed",
                    "message": "维修包未通过独立验收",
                },
                "heartbeat_at": _timestamp(),
                "last_progress_at": _timestamp(),
            }
            return
        action_id = str(content.get("action_id") or "")
        body = (
            "维修候选已通过独立验收，等待用户确认。\n"
            "动作ID：{}\n"
            "风险等级：{}\n"
            "下一步：确认 #{}"
        ).format(
            action_id,
            str((content.get("bundle") or {}).get("risk_class") or ""),
            action_id,
        )
        now = _timestamp()
        yield {
            "agent_id": agent_id,
            "stage": "completed",
            "current_step": "维修候选汇总完成",
            "progress_signature": "completed",
            "heartbeat_at": now,
            "last_progress_at": now,
            "result": {
                "status": "succeeded",
                "summary": body.splitlines()[0],
                "artifact_type": "document_result",
                "artifact_content": {
                    "title": "维修候选验收报告",
                    "body": body,
                },
                "evidence_refs": [
                    str(content.get("bundle_sha256") or ""),
                ],
            },
        }


__all__ = [
    "RepairAgentNodeRuntime",
    "RepairVerificationNodeRuntime",
    "RepairSummaryRuntime",
]
