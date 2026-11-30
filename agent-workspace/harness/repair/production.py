from __future__ import annotations

import time
import threading
import json
import urllib.request
from pathlib import Path

from .executor import RepairExecutor
from .inspector import RepairInspector
from .probes import HttpJsonProbe, SqliteIntegrityProbe
from .production_tools import ProductionRepairReadTools
from .sandbox import RepairSandbox
from .services import RegisteredServiceController
from .store import RepairStore
from .tools import build_default_tools
from .verification import RepairBundleVerifier
from .verification_sandbox import RepairVerificationSandbox


def _read_api_json(url, timeout=10):
    request = urllib.request.Request(
        url,
        headers={"Accept": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return (
            int(getattr(response, "status", 200) or 200),
            json.loads(response.read().decode("utf-8")),
        )


def _verify_hermes_release(context, service_ids):
    def safe_chat_probe():
        try:
            value = context._chat_probe()
            return (
                dict(value)
                if isinstance(value, dict)
                else {"ok": False, "error": "invalid_chat_probe"}
            )
        except Exception as exc:
            return {
                "ok": False,
                "error": type(exc).__name__,
                "detail": str(exc)[:200],
            }

    health = {}
    try:
        status, payload = _read_api_json(
            "http://127.0.0.1:8765/api/health"
        )
        health = {
            "ok": status == 200 and bool(payload.get("runtimeOnline")),
            "http_status": status,
            "payload": payload,
        }
    except Exception as exc:
        health = {
            "ok": False,
            "error": type(exc).__name__,
            "detail": str(exc)[:200],
        }
    kernel = dict(
        (health.get("payload") or {}).get("agentKernel") or {}
    )
    install = dict(kernel.get("install") or {})
    gateway = dict(kernel.get("gateway") or {})
    kernel_result = {
        "ok": bool(
            kernel.get("mode") == "hermes"
            and install.get("ok")
            and gateway.get("healthy")
        ),
        "mode": kernel.get("mode"),
        "install": install,
        "gateway": gateway,
    }
    chat = safe_chat_probe()
    chat["ok"] = bool(
        chat.get("ok")
        and chat.get("mode") == "model"
        and chat.get("kernel") == "hermes"
    )
    services = []
    for service_id in service_ids:
        consecutive = 0
        last = {}
        for _ in range(20):
            last = context.service_controller.health(service_id)
            if last.get("ok"):
                consecutive += 1
                if consecutive >= 2:
                    break
            else:
                consecutive = 0
            time.sleep(0.5)
        services.append({
            "service_id": service_id,
            "ok": consecutive >= 2,
            "consecutive_healthy_samples": consecutive,
            "last": last,
        })
    return {
        "ok": bool(
            health.get("ok")
            and kernel_result["ok"]
            and chat.get("ok")
            and bool(service_ids)
            and all(item.get("ok") for item in services)
        ),
        "health": {
            "ok": bool(health.get("ok")),
            "http_status": health.get("http_status"),
        },
        "kernel": kernel_result,
        "chat": chat,
        "services": services,
    }


def _default_planner(context):
    from modules import ai_reviewer

    return ai_reviewer.plan_repair_next(context)


def _default_reviewer(context):
    from modules import ai_reviewer

    return ai_reviewer.verify_repair_bundle(context)


class RepairProductionContext:
    def __init__(
        self,
        project_root,
        data_dir,
        *,
        planner=None,
        reviewer=None,
        service_controller=None,
        process_lister=None,
        api_reader=None,
    ):
        self.project_root = Path(project_root).resolve()
        self.data_dir = Path(data_dir).resolve()
        self.repair_runs = (self.data_dir / "repair_runs").resolve()
        self.repair_runs.mkdir(parents=True, exist_ok=True)
        self.store = RepairStore(
            self.data_dir / "repair_agent.db"
        )
        self.service_controller = (
            service_controller
            or RegisteredServiceController(
                self.project_root,
                process_lister=process_lister,
            )
        )
        self.agent_sandbox = RepairSandbox(
            self.repair_runs / "sandbox"
        )
        self.read_tools = ProductionRepairReadTools(
            self.project_root,
            self.data_dir,
            process_lister=process_lister,
            api_reader=api_reader,
        )
        self.tools = build_default_tools(
            self.agent_sandbox,
            self.read_tools.providers(),
        )
        self.planner = planner or _default_planner
        self.verification_sandbox = RepairVerificationSandbox(
            self.project_root,
            bundle_root=self.repair_runs,
            service_controller=self.service_controller,
        )
        self.verifier = RepairBundleVerifier(
            sandbox=self.verification_sandbox,
            reviewer=reviewer or _default_reviewer,
        )
        self.executor = RepairExecutor(
            store=self.store,
            project_root=self.project_root,
            bundle_root=self.repair_runs,
            service_controller=self.service_controller,
            post_verifier=self.post_verify,
        )
        self.inspector = RepairInspector(
            self.store,
            self._build_probes(),
        )

    def _build_probes(self):
        probes = [
            HttpJsonProbe(
                check_id="service.agent_backend.health",
                scope="service:agent_backend",
                url="http://127.0.0.1:8765/api/health",
                expected_field="ok",
                interval_seconds=30,
                failure_threshold=3,
                failure_window_seconds=90,
                recovery_threshold=2,
            )
        ]
        databases = {
            "data_store": self.project_root / "data_store.db",
            "governance": self.project_root / "governance.db",
            "research": (
                self.project_root / "research" / "knowledge.db"
            ),
            "message_agent": self.project_root / "message_agent.db",
            "wechat_channel": self.data_dir / "wechat_channel.db",
            "repair_agent": self.data_dir / "repair_agent.db",
        }
        for name, path in databases.items():
            probes.append(SqliteIntegrityProbe(
                check_id="database.{}.integrity".format(name),
                scope="database:" + name,
                db_path=path,
                interval_seconds=300,
                failure_window_seconds=300,
                recovery_threshold=1,
            ))
        return probes

    def knowledge_pack(self, incident):
        current_id = str((incident or {}).get("incident_id") or "")
        history = []
        for item in self.store.list_incidents()[:20]:
            if item.get("incident_id") == current_id:
                continue
            bundle = self.store.latest_bundle_for_incident(
                item.get("incident_id")
            )
            history.append({
                "incident_id": item.get("incident_id"),
                "scope": item.get("scope"),
                "symptom": item.get("symptom"),
                "status": item.get("status"),
                "bundle": {
                    "action_id": bundle.get("action_id"),
                    "risk_class": bundle.get("risk_class"),
                    "root_cause": bundle.get("root_cause"),
                } if bundle else None,
            })
            if len(history) >= 5:
                break
        return {
            "recent_incidents": history,
            "rules": [
                "历史成功不替代当前证据",
                "禁止执行维修包外的命令",
                "生产执行必须经用户精确确认",
            ],
        }

    def post_verify(self, bundle, context):
        service_ids = [
            str((step.get("arguments") or [""])[0])
            for step in bundle.get("execution_steps") or []
            if step.get("action") == "service.restart"
            and (step.get("arguments") or [])
        ]
        if str(bundle.get("bundle_kind") or "") == "release":
            release_check = _verify_hermes_release(
                self,
                service_ids,
            )
            service_results = release_check.get("services") or []
            kernel_result = release_check.get("kernel") or {}
            chat_result = release_check.get("chat") or {}
            release_ok = bool(release_check.get("ok"))
        else:
            service_results = []
            for service_id in service_ids:
                samples = 0
                last = {}
                for _ in range(20):
                    last = self.service_controller.health(service_id)
                    samples = samples + 1 if last.get("ok") else 0
                    if samples >= 2:
                        break
                    time.sleep(0.5)
                service_results.append({
                    "service_id": service_id,
                    "ok": samples >= 2,
                    "consecutive_healthy_samples": samples,
                    "last": last,
                })
            kernel_result = {}
            chat_result = {}
            release_ok = True
        file_results = []
        for change in (
            (bundle.get("change_set") or {}).get("file_changes") or []
        ):
            change_type = str(
                change.get("change_type") or "replace"
            ).strip().lower()
            target = Path(str(change.get("path") or ""))
            if not target.is_absolute():
                target = self.project_root / target
            target = target.resolve()
            if change_type == "delete":
                file_results.append({
                    "path": str(target),
                    "change_type": "delete",
                    "ok": not target.exists(),
                })
                continue
            replacement = Path(
                str(change.get("replacement_file") or "")
            )
            if not replacement.is_absolute():
                replacement = self.repair_runs / replacement
            replacement = replacement.resolve()
            file_results.append({
                "path": str(target),
                "change_type": change_type,
                "ok": target.is_file()
                and replacement.is_file()
                and target.read_bytes() == replacement.read_bytes(),
            })
        ok = release_ok and all(
            item["ok"] for item in service_results
        ) and all(
            item["ok"] for item in file_results
        )
        return {
            "ok": ok,
            "reason": "" if ok else "post_verification_failed",
            "services": service_results,
            "kernel": kernel_result,
            "chat": chat_result,
            "files": file_results,
        }

    def _chat_probe(self):
        request = urllib.request.Request(
            "http://127.0.0.1:8765/api/agent/chat",
            data=json.dumps({
                "message": "只回复：Hermes部署验收",
                "conversationId": "hermes_release_post_verify",
                "conversationTitle": "内核部署验收",
                "history": [],
            }, ensure_ascii=False).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Origin": "http://127.0.0.1:8765",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(
                request,
                timeout=120,
            ) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except Exception as exc:
            return {
                "ok": False,
                "error": type(exc).__name__,
                "detail": str(exc)[:200],
            }
        meta = dict(payload.get("meta") or {})
        return {
            "ok": bool(
                payload.get("ok")
                and payload.get("mode") == "model"
                and meta.get("kernel") == "hermes"
            ),
            "mode": payload.get("mode"),
            "kernel": meta.get("kernel"),
            "error_code": payload.get("errorCode"),
        }

    def supervisor_kwargs(self):
        return {
            "repair_store": self.store,
            "repair_planner": self.planner,
            "repair_tools": self.tools,
            "repair_knowledge_reader": self.knowledge_pack,
            "repair_verifier": self.verifier,
        }

    def close(self):
        self.verification_sandbox.close()


class _LazyRepairStore:
    def __init__(self, owner):
        self.owner = owner

    def __getattr__(self, name):
        return getattr(self.owner.get().store, name)


class _LazyRepairTools:
    def __init__(self, owner):
        self.owner = owner

    @property
    def allowed_tools(self):
        return self.owner.get().tools.allowed_tools

    def invoke(self, tool_call):
        return self.owner.get().tools.invoke(tool_call)


class _LazyRepairVerifier:
    def __init__(self, owner):
        self.owner = owner

    def verify(self, bundle, context):
        return self.owner.get().verifier.verify(bundle, context)


class LazyRepairProductionContext:
    def __init__(self, project_root, data_dir, **options):
        self.project_root = Path(project_root).resolve()
        self.data_dir = Path(data_dir).resolve()
        self.options = dict(options)
        self._context = None
        self._lock = threading.RLock()
        self.store = _LazyRepairStore(self)
        self.tools = _LazyRepairTools(self)
        self.verifier = _LazyRepairVerifier(self)

    @property
    def initialized(self):
        return self._context is not None

    def get(self):
        with self._lock:
            if self._context is None:
                self._context = RepairProductionContext(
                    self.project_root,
                    self.data_dir,
                    **self.options,
                )
            return self._context

    def planner(self, context):
        return self.get().planner(context)

    def knowledge_reader(self, incident):
        return self.get().knowledge_pack(incident)

    def supervisor_kwargs(self):
        return {
            "repair_store": self.store,
            "repair_planner": self.planner,
            "repair_tools": self.tools,
            "repair_knowledge_reader": self.knowledge_reader,
            "repair_verifier": self.verifier,
        }

    def close(self):
        with self._lock:
            context = self._context
            self._context = None
        if context is not None:
            context.close()


__all__ = [
    "LazyRepairProductionContext",
    "RepairProductionContext",
]
