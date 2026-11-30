from __future__ import annotations

import hashlib
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[3]
# 本清单只定义部署真相指纹的覆盖范围，不是写权限白名单。
# 每次 Mission 的实际写入范围由 CodingMissionSpec.allowed_paths 与
# build_release_bundle 中的逐文件校验共同限制。
RELEASE_FILES = (
    "agent-workspace/harness/supervisor/release.py",
    "agent-workspace/harness/supervisor/capabilities.py",
    "agent-workspace/harness/supervisor/policy_engine.py",
    "agent-workspace/harness/supervisor/security_models.py",
    "agent-workspace/harness/supervisor/engine.py",
    "agent-workspace/harness/supervisor/artifact_schemas.py",
    "agent-workspace/harness/supervisor/governance_scopes.py",
    "agent-workspace/harness/supervisor/leader_ladder_context.py",
    "agent-workspace/harness/supervisor/leader_ladder_publish.py",
    "agent-workspace/harness/supervisor/leader_ladder_relation_graph.py",
    "agent-workspace/harness/supervisor/leader_ladder_runtime.py",
    "agent-workspace/harness/supervisor/leader_sandbox.py",
    "agent-workspace/harness/supervisor/registry.py",
    "agent-workspace/harness/supervisor/role_catalog.py",
    "agent-workspace/harness/supervisor/demo/scenarios/wechat_douyin_ladder_v1.json",
    "agent-workspace/harness/supervisor/tool_broker.py",
    "agent-workspace/harness/supervisor/tool_loop.py",
    "agent-workspace/harness/supervisor/routing.py",
    "agent-workspace/harness/supervisor/tool_governance.py",
    "agent-workspace/harness/supervisor/hitl/contracts.py",
    "agent-workspace/harness/supervisor/hitl/service.py",
    "agent-workspace/harness/supervisor/hitl/store.py",
    "agent-workspace/harness/supervisor/evaluation/contracts.py",
    "agent-workspace/harness/supervisor/evaluation/evaluator.py",
    "agent-workspace/harness/supervisor/evaluation/runner.py",
    "agent-workspace/harness/supervisor/evaluation/release_gate.py",
    "agent-workspace/harness/supervisor/evaluation/regressions/v1.json",
    "agent-workspace/harness/supervisor/agentic_rag/contracts.py",
    "agent-workspace/harness/supervisor/agentic_rag/controller.py",
    "agent-workspace/harness/supervisor/agentic_rag/gateway.py",
    "agent-workspace/harness/supervisor/agentic_rag/retrievers.py",
    "agent-workspace/harness/supervisor/agentic_rag/rewrite.py",
    "agent-workspace/harness/supervisor/agentic_rag/sufficiency.py",
    "agent-workspace/harness/coding/__init__.py",
    "agent-workspace/harness/coding/coding_tools.py",
    "agent-workspace/harness/coding/hermes_release_agent.py",
    "agent-workspace/harness/coding/hermes_release_runtime.py",
    "agent-workspace/harness/coding/release_bundle.py",
    "agent-workspace/harness/coding/release_contracts.py",
    "agent-workspace/harness/coding/release_runtime.py",
    "agent-workspace/harness/coding/release_service.py",
    "agent-workspace/harness/coding/release_store.py",
    "agent-workspace/harness/coding/snapshot.py",
    "agent-workspace/harness/coding/wsl_bridge.py",
    "agent-workspace/harness/coding/wsl_worker.py",
    "agent-workspace/harness/repair/executor.py",
    "agent-workspace/harness/repair/production.py",
    "agent-workspace/backend/repair_control_api.py",
    "agent-workspace/backend/repair_control_server.py",
    "agent-workspace/backend/supervisor_api.py",
    "agent-workspace/backend/server.py",
    "agent-workspace/backend/agent_wechat.py",
    "agent-workspace/backend/chat_context_engineering.py",
    "agent-workspace/backend/chat_observability.py",
    "agent-workspace/backend/hermes_runtime.py",
    "agent-workspace/backend/runtime_supervisor.py",
    "agent-workspace/backend/wechat_research.py",
    "agent-workspace/hermes/plugin/astock_readonly/__init__.py",
    "agent-workspace/hermes/plugin/astock_readonly/client.py",
    "agent-workspace/hermes/plugin/astock_readonly/contracts.py",
    "agent-workspace/hermes/plugin/astock_readonly/plugin.py",
    "agent-workspace/hermes/plugin/astock_readonly/plugin.yaml",
    "agent-workspace/hermes/plugin/astock_coding/__init__.py",
    "agent-workspace/hermes/plugin/astock_coding/client.py",
    "agent-workspace/hermes/plugin/astock_coding/contracts.py",
    "agent-workspace/hermes/plugin/astock_coding/plugin.py",
    "agent-workspace/hermes/plugin/astock_coding/plugin.yaml",
    "agent-workspace/hermes/profile/config.template.yaml",
    "agent-workspace/protocol_runtime/mcp_server.py",
    "agent-workspace/src/lib/supervisor.ts",
    "agent-workspace/src/pages/OperationsPage.tsx",
    "agent-workspace/src/pages/SettingsPage.tsx",
    "agent-workspace/src/components/CodingReleasePanel.tsx",
    "agent-workspace/src/lib/codingRelease.ts",
    "agent-workspace/src/components/ResearchSectorLadder.tsx",
    "agent-workspace/src/types.ts",
    "agent-workspace/src/App.css",
    "modules/ai_model_config.py",
    "modules/ai_reviewer.py",
    "modules/research_store.py",
    "panel.py",
    "tools/research_cli.py",
    "tools/agent_release_gate.py",
    "tools/coding_release_hermes_smoke.py",
    "tools/coding_release_wsl_smoke.py",
    "tools/configure_hermes_astock.py",
    "tools/setup_hermes_astock.ps1",
    "tools/setup_coding_lab_wsl.ps1",
)
UPGRADE_MODULES = (
    "hitl",
    "evaluation",
    "routing",
    "agentic_rag",
    "tool_governance",
)


def fingerprint_files(root, files=RELEASE_FILES):
    root = Path(root).resolve()
    digest = hashlib.sha256()
    for relative in sorted(str(item).replace("\\", "/") for item in files):
        path = (root / relative).resolve()
        try:
            relative_bytes = path.relative_to(root).as_posix().encode("utf-8")
        except ValueError:
            relative_bytes = relative.encode("utf-8")
        digest.update(relative_bytes)
        digest.update(b"\0")
        if path.is_file():
            digest.update(path.read_bytes())
        else:
            digest.update(b"<missing>")
        digest.update(b"\0")
    return "sha256:" + digest.hexdigest()


def source_fingerprint(root=None):
    return fingerprint_files(
        Path(root or PROJECT_ROOT),
        RELEASE_FILES,
    )


def build_deployment_truth(source_hash, probe):
    health_status, health = probe("/api/health")
    upgrade_status, upgrade = probe("/api/supervisor/upgrade/status")
    backend_reachable = int(health_status or 0) == 200
    endpoint_loaded = int(upgrade_status or 0) == 200
    release = dict((upgrade or {}).get("release") or {})
    loaded_hash = str(release.get("source_fingerprint") or "")
    release_matches = bool(
        endpoint_loaded and loaded_hash and loaded_hash == source_hash
    )
    loaded_modules = dict((upgrade or {}).get("modules") or {})
    evaluation = dict(loaded_modules.get("evaluation") or {})
    evaluation_gate_ok = bool(evaluation.get("release_gate_ok"))
    modules = {}
    for name in UPGRADE_MODULES:
        module = dict(loaded_modules.get(name) or {})
        modules[name] = {
            "source_complete": True,
            "backend_loaded": bool(endpoint_loaded),
            "mode": str(module.get("mode") or "shadow"),
        }
    if not endpoint_loaded:
        deployment_state = "source_only"
    elif not release_matches:
        deployment_state = "loaded_stale"
    elif not evaluation_gate_ok:
        deployment_state = "release_gate_failed"
    else:
        deployment_state = "loaded_shadow"
    return {
        "ok": True,
        "source_release_hash": str(source_hash),
        "backend_reachable": backend_reachable,
        "health": dict(health or {}),
        "upgrade_endpoint_loaded": endpoint_loaded,
        "backend_release_hash": loaded_hash,
        "release_matches": release_matches,
        "service_stale": bool(release_matches is False and endpoint_loaded),
        "service_started_at": str(
            release.get("service_started_at") or ""
        ),
        "deployment_state": deployment_state,
        "evaluation_gate_ok": evaluation_gate_ok,
        "modules": modules,
    }


__all__ = [
    "PROJECT_ROOT",
    "RELEASE_FILES",
    "UPGRADE_MODULES",
    "build_deployment_truth",
    "fingerprint_files",
    "source_fingerprint",
]
