from __future__ import annotations

from datetime import datetime

from harness.contracts import stable_hash


class ProtocolStore:
    def __init__(self, security_store):
        self.security_store = security_store

    def _key(self, protocol, resource_id):
        return f"{protocol}__{resource_id}"

    def _now(self):
        return datetime.now().astimezone().isoformat(
            timespec="milliseconds"
        )

    def get_server(self, protocol, resource_id):
        try:
            return self.security_store.load(
                "protocol_servers",
                self._key(protocol, resource_id),
            )
        except FileNotFoundError:
            return None

    def list_servers(self):
        return sorted(
            self.security_store.list("protocol_servers"),
            key=lambda item: str(item.get("discovered_at") or ""),
        )

    def list_events(self):
        return sorted(
            self.security_store.list("protocol_events"),
            key=lambda item: str(item.get("created_at") or ""),
        )

    def save_task_link(self, link):
        payload = dict(link or {})
        task_id = str(payload.get("task_id") or "")
        message_id = str(payload.get("message_id") or "")
        if not task_id and not message_id:
            raise ValueError("task_link_id_required")
        key = stable_hash({
            "task_id": task_id,
            "message_id": "" if task_id else message_id,
        })
        payload["updated_at"] = self._now()
        self.security_store.save(
            "protocol_task_links",
            key,
            payload,
        )
        return payload

    def get_task_link(self, task_id):
        try:
            return self.security_store.load(
                "protocol_task_links",
                stable_hash({
                    "task_id": str(task_id or ""),
                    "message_id": "",
                }),
            )
        except FileNotFoundError:
            return None

    def list_task_links(self):
        return self.security_store.list("protocol_task_links")

    def observe_discovery(self, protocol, resource_id, payload):
        protocol = str(protocol or "").strip().lower()
        resource_id = str(resource_id or "").strip()
        if protocol not in {"mcp", "a2a"} or not resource_id:
            raise ValueError("invalid_discovery")
        fingerprint = stable_hash(payload)
        key = self._key(protocol, resource_id)
        current = self.get_server(protocol, resource_id)
        now = self._now()
        if current is None:
            status = "new"
            record = {
                "protocol": protocol,
                "resource_id": resource_id,
                "fingerprint": fingerprint,
                "payload": payload,
                "status": "ready",
                "discovered_at": now,
                "last_seen_at": now,
            }
            self.security_store.save(
                "protocol_servers",
                key,
                record,
            )
        elif str(current.get("fingerprint") or "") == fingerprint:
            status = "unchanged"
            record = {
                **current,
                "last_seen_at": now,
            }
            self.security_store.save(
                "protocol_servers",
                key,
                record,
            )
        else:
            status = "schema_drift_blocked"
            record = current
        if status == "schema_drift_blocked":
            self.record_event(
                protocol=protocol,
                kind="discovery",
                status=status,
                resource_id=resource_id,
                error_code="schema_drift_blocked",
                origin="schema",
                details={"fingerprint": fingerprint},
            )
        return {
            "status": status,
            "fingerprint": fingerprint,
            "record": record,
        }

    def record_event(
        self,
        *,
        protocol,
        kind,
        status,
        resource_id="",
        duration_ms=None,
        error_code="",
        origin="",
        recovery_action="",
        retryable=False,
        autonomous_recovery_eligible=False,
        terminal_failure=False,
        human_takeover=False,
        transient_retry=False,
        a2a_resume=False,
        details=None,
    ):
        now = self._now()
        payload = {
            "event_id": "proto_evt_" + stable_hash({
                "protocol": protocol,
                "kind": kind,
                "status": status,
                "resource_id": resource_id,
                "now": now,
                "details": details or {},
            })[:24],
            "protocol": str(protocol or ""),
            "kind": str(kind or ""),
            "status": str(status or ""),
            "resource_id": str(resource_id or ""),
            "duration_ms": (
                round(float(duration_ms), 3)
                if duration_ms is not None
                else None
            ),
            "error_code": str(error_code or ""),
            "origin": str(origin or ""),
            "recovery_action": str(recovery_action or ""),
            "retryable": bool(retryable),
            "autonomous_recovery_eligible": bool(
                autonomous_recovery_eligible
            ),
            "terminal_failure": bool(terminal_failure),
            "human_takeover": bool(human_takeover),
            "transient_retry": bool(transient_retry),
            "a2a_resume": bool(a2a_resume),
            "created_at": now,
            "details": dict(details or {}),
        }
        self.security_store.save(
            "protocol_events",
            payload["event_id"],
            payload,
        )
        return payload


__all__ = ["ProtocolStore"]
