from __future__ import annotations

import json
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

from harness.contracts import stable_hash
from harness.repair.supervisor_runtime import (
    RepairAgentNodeRuntime,
    RepairSummaryRuntime,
    RepairVerificationNodeRuntime,
)

from . import contracts, demo, models
from .approvals import ApprovalService
from .agent_catalog import build_agent_catalog
from .artifacts import ArtifactStore
from .fake_agents import FakeAgentRuntime
from .general import GeneralAgentRuntime
from .leader_sandbox import (
    LeaderStrategySandboxRuntime,
    LeaderVerificationSandboxRuntime,
    MainSummarySandboxRuntime,
    build_leader_candidate,
    build_verification_report,
)
from .leader_ladder_context import build_leader_ladder_context
from .leader_ladder_publish import publish_leader_ladder
from .leader_ladder_runtime import (
    LeaderLadderContextRuntime,
    LeaderLadderPublishRuntime,
    LeaderLadderSynthesisRuntime,
    LeaderLadderVerificationRuntime,
)
from .knowledge_runtime import (
    DataSnapshotRuntime,
    KnowledgeCandidateRuntime,
)
from .monitor import MonitorObservation, TaskMonitor
from .operations import OperationsAgentRuntime
from .panel_agent import PanelAgentRuntime
from .policy_engine import PolicyEngine
from .providers import AgentCallGateway, ProviderRegistry
from .protocol_gateway import ProtocolGateway
from .registry import AgentRegistry
from .release import source_fingerprint
from .routing import StepModelRouter
from .research import ResearchAgentRuntime
from .research_batch import (
    ResearchBatchAgentRuntime,
    ResearchLiveAgentRuntime,
)
from .research_ingest import (
    ResearchIngestAgentRuntime,
    ResearchIngestService,
)
from .security_models import CapabilityGrant, PolicyRequest
from .security_store import SecurityStore
from .strategy_agents import (
    EtfStrategySandboxRuntime,
    EtfVerificationSandboxRuntime,
    StockStrategySandboxRuntime,
    StockVerificationSandboxRuntime,
    StrategyReplayService,
    build_etf_strategy_candidate,
    build_stock_strategy_candidate,
    build_strategy_verification_report,
)
from .store import SupervisorStore
from .task_profiles import TaskProfileRegistry
from .tool_broker import ToolBroker, ToolManifest
from .tool_loop import AgentToolLoop, AgentToolLoopRuntime
from .tool_governance import ToolGovernanceCatalog
from .evaluation.regressions import default_manifest
from .evaluation.release_gate import (
    PROJECT_ROOT as RELEASE_GATE_ROOT,
    load_release_gate,
)
from .observability.contracts import ObservationEvent
from .observability.store import ObservabilityStore
from .hitl.contracts import HITLTransitionError, PendingSideEffect
from .hitl.service import HITLService
from .hitl.store import HITLStore
from .capabilities import (
    HIGH_RISK_CAPABILITIES,
    READ_ONLY_CAPABILITIES,
    SANDBOX_CAPABILITIES,
)
from .writer_queue import SingleWriterQueue


class SupervisorEngine:
    def __init__(
        self,
        root,
        operations_reader=None,
        research_reader=None,
        research_batch_reader=None,
        research_ingest_service=None,
        douyin_service=None,
        data_broker_reader=None,
        leader_context_reader=None,
        leader_ladder_context_reader=None,
        leader_ladder_ai_reader=None,
        leader_ladder_event_writer=None,
        leader_ladder_reports_dir=None,
        repair_store=None,
        repair_planner=None,
        repair_tools=None,
        repair_knowledge_reader=None,
        repair_verifier=None,
        security_mode="shadow",
        tool_planner=None,
        skill_registry=None,
        task_profile_registry=None,
        general_workspace_reader=None,
        panel_reader=None,
        protocol_gateway=None,
        observability=None,
        compensation_resolver=None,
        step_router=None,
    ):
        if security_mode not in {"off", "shadow", "enforce"}:
            raise ValueError("invalid_security_mode")
        self.store = SupervisorStore(root)
        self.execution_owner = (
            "supervisor_" + uuid.uuid4().hex
        )
        self.service_started_at = datetime.now().astimezone().isoformat(
            timespec="milliseconds"
        )
        self.loaded_release_fingerprint = source_fingerprint()
        self.security_mode = security_mode
        self.compensation_resolver = compensation_resolver
        self.step_router = step_router or StepModelRouter()
        self.security_store = SecurityStore(self.store.root)
        self.observability = (
            observability
            or ObservabilityStore(self.store.root / "observability.db")
        )
        self.approvals = ApprovalService(self.security_store)
        self.hitl_store = HITLStore(self.store.root / "hitl.db")
        self.hitl = HITLService(
            self.hitl_store,
            approvals=self.approvals,
        )
        self.protocols = (
            protocol_gateway
            or ProtocolGateway(
                self.store.root,
                security_store=self.security_store,
            )
        )
        self.policy = PolicyEngine()
        self.providers = ProviderRegistry()
        self.tools = ToolBroker(
            self.policy,
            provider_registry=self.providers,
            telemetry=self.security_store,
        )
        self.writer_queue = SingleWriterQueue(
            self.security_store,
            owner_id=self.execution_owner,
        )
        self.artifacts = ArtifactStore(self.store.root / "artifacts")
        self.registry = AgentRegistry.default()
        self.agent_calls = AgentCallGateway(
            self.registry,
            self.tools.providers,
        )
        self.fake_agents = FakeAgentRuntime()
        self.operations_agents = OperationsAgentRuntime(
            operations_reader or (lambda: {})
        )
        self.general_agents = GeneralAgentRuntime(
            general_workspace_reader or operations_reader or (lambda: {}),
            self.store.root / "document_sandbox",
        )
        self.panel_agents = PanelAgentRuntime(
            panel_reader or (lambda: {}),
            self.store.root / "panel_sandbox",
        )
        strategy_root = self.store.root / "strategy_sandbox"
        self.etf_strategy_agents = EtfStrategySandboxRuntime(
            self.operations_agents.reader,
            strategy_root / "etf",
        )
        self.etf_verifiers = EtfVerificationSandboxRuntime(
            strategy_root / "etf"
        )
        self.stock_strategy_agents = StockStrategySandboxRuntime(
            self.operations_agents.reader,
            strategy_root / "stock",
        )
        self.stock_verifiers = StockVerificationSandboxRuntime(
            strategy_root / "stock"
        )
        self.strategy_replay = StrategyReplayService(strategy_root)
        self.runtime_kinds = {
            "fake_success_agent": "demo",
            "fake_loop_agent": "demo",
            "fake_permission_agent": "demo",
            "operations_agent": "supervisor",
            "research_agent": "supervisor",
            "wechat_channel_agent": "production_service",
            "knowledge_agent": "supervisor",
            "general_agent": "supervisor",
            "repair_agent": "repair_control_plane",
            "repair_verification_agent": "repair_control_plane",
            "main_agent": "supervisor",
            "leader_strategy_agent": "supervisor",
            "leader_verification_agent": "supervisor",
            "ladder_synthesis_agent": "supervisor",
            "ladder_verification_agent": "supervisor",
            "ladder_publisher_agent": "supervisor",
            "panel_agent": "supervisor",
            "etf_strategy_agent": "supervisor",
            "etf_verification_agent": "supervisor",
            "stock_strategy_agent": "supervisor",
            "stock_verification_agent": "supervisor",
        }
        self.research_agents = ResearchAgentRuntime(
            research_reader or (lambda: {}),
            self.store.root / "research_sandbox.db",
        )
        self.research_batch_agents = ResearchBatchAgentRuntime(
            research_batch_reader or (lambda: {}),
            self.store.root / "research_sandbox.db",
        )
        live_extractor = (
            douyin_service.extract
            if douyin_service is not None
            else (lambda *args, **kwargs: {})
        )
        self.research_live_agents = ResearchLiveAgentRuntime(
            live_extractor,
            self.store.root / "research_sandbox.db",
        )
        default_ingest_service = ResearchIngestService(
            Path(__file__).resolve().parents[3]
        )
        self.research_ingest_agents = ResearchIngestAgentRuntime(
            research_ingest_service or default_ingest_service
        )
        self.data_snapshot_agents = DataSnapshotRuntime(
            data_broker_reader or (lambda inputs: {})
        )
        self.knowledge_agents = KnowledgeCandidateRuntime(
            self.store.root / "wiki"
        )
        leader_sandbox_root = self.store.root / "leader_sandbox"
        self.leader_agents = LeaderStrategySandboxRuntime(
            leader_sandbox_root,
            context_reader=leader_context_reader,
        )
        self.leader_verifiers = LeaderVerificationSandboxRuntime(
            leader_sandbox_root
        )
        project_root = Path(__file__).resolve().parents[3]
        ladder_context_reader = leader_ladder_context_reader
        if ladder_context_reader is None:
            def ladder_context_reader(inputs):
                values = dict(inputs or {})
                cutoff = str(
                    values.get("knowledge_cutoff") or ""
                ).strip()
                trade_date = str(
                    values.get("trade_date") or cutoff[:10]
                ).strip()
                batch_ids = values.get("batch_ids")
                if batch_ids is None:
                    batch_ids = values.get("batch_id") or []
                return build_leader_ladder_context(
                    project_root,
                    trade_date,
                    cutoff,
                    batch_ids,
                )
        if leader_ladder_ai_reader is None:
            from modules import ai_reviewer
            ladder_ai_reader = ai_reviewer.leader_ladder_research
        else:
            ladder_ai_reader = leader_ladder_ai_reader
        ladder_event_writer = leader_ladder_event_writer
        if ladder_event_writer is None:
            ladder_event_writer = None
        ladder_reports_dir = (
            Path(leader_ladder_reports_dir)
            if leader_ladder_reports_dir is not None
            else project_root / "research" / "reports"
        )
        self.ladder_context_agents = LeaderLadderContextRuntime(
            ladder_context_reader
        )
        self.ladder_synthesis_agents = LeaderLadderSynthesisRuntime(
            ladder_ai_reader
        )
        self.ladder_verification_agents = (
            LeaderLadderVerificationRuntime()
        )
        self.ladder_publisher_agents = LeaderLadderPublishRuntime(
            publisher=publish_leader_ladder,
            reports_dir=ladder_reports_dir,
            event_writer=ladder_event_writer,
        )
        self.repair_agents = RepairAgentNodeRuntime(
            repair_store,
            planner=repair_planner,
            tools=repair_tools,
            knowledge_reader=repair_knowledge_reader,
        )
        self.repair_verifiers = RepairVerificationNodeRuntime(
            repair_store,
            verifier=repair_verifier,
        )
        self.repair_summaries = RepairSummaryRuntime()
        self.main_summarizers = MainSummarySandboxRuntime()
        self.monitor = TaskMonitor()
        self._stopped = (self.store.root / "EMERGENCY_STOP").exists()
        self._register_read_tools()
        self.tool_loop_agents = AgentToolLoopRuntime(
            AgentToolLoop(
                self.tools,
                self.registry,
                profile_registry=(
                    task_profile_registry
                    or skill_registry
                    or TaskProfileRegistry.default()
                ),
                planner=tool_planner,
                security_mode=self.security_mode,
                observability=self.observability,
                router=self.step_router,
            )
        )
        self.recover_stale_runs()

    def plan_agent_call(self, **kwargs):
        return self.agent_calls.plan(**kwargs)

    def protocol_status(self):
        return self.protocols.protocol_status()

    def evaluation_status(self):
        try:
            manifest = default_manifest()
            current_release_fingerprint = source_fingerprint()
            release_gate = load_release_gate(
                RELEASE_GATE_ROOT,
                current_release_fingerprint,
            )
            return {
                "manifest_id": manifest.manifest_id,
                "manifest_version": manifest.version,
                "manifest_hash": manifest.manifest_hash,
                "manifest_verified": manifest.verify(),
                "case_count": len(manifest.cases),
                "gate_mode": "fail_closed",
                "release_gate_ok": bool(
                    release_gate.get("ok")
                ),
                "release_gate_status": str(
                    release_gate.get("status") or "missing"
                ),
                "release_gate_checked_at": str(
                    release_gate.get("checked_at") or ""
                ),
                "release_gate_source_fingerprint": str(
                    release_gate.get("source_fingerprint") or ""
                ),
                "release_gate_tests": list(
                    release_gate.get("tests") or []
                ),
            }
        except Exception as exc:
            return {
                "manifest_id": "",
                "manifest_version": "",
                "manifest_hash": "",
                "manifest_verified": False,
                "case_count": 0,
                "gate_mode": "fail_closed",
                "release_gate_ok": False,
                "release_gate_status": "error",
                "error": type(exc).__name__,
            }

    def routing_status(self):
        return {
            "version": self.step_router.version,
            "mode": "shadow",
            "production_routing_enabled": False,
            "tool_loop_instrumented": True,
            "deterministic_safety_unchanged": True,
        }

    def agentic_rag_status(self):
        return {
            "core_available": True,
            "production_retrieval_enabled": False,
            "available_sources": ["memory", "research"],
            "query_rewrite": "deterministic",
            "budgeted": True,
            "evidence_sufficiency_gate": True,
            "network_access_required": False,
        }

    def tool_governance_status(self):
        catalog = ToolGovernanceCatalog.from_tool_manifests(
            self.tools.manifests()
        )
        snapshot = catalog.snapshot()
        return {
            "catalog_size": snapshot["count"],
            "catalog_hash": snapshot["catalog_hash"],
            "schema_version": snapshot["schema_version"],
            "schema_drift_gate": "fail_closed",
            "permission_narrowed_only": True,
        }

    def upgrade_status(self):
        hitl = {
            "metrics": self.hitl.metrics(),
            "health": self.hitl.health(),
        }
        current_release_fingerprint = source_fingerprint()
        return {
            "ok": True,
            "release": {
                "source_fingerprint": self.loaded_release_fingerprint,
                "current_source_fingerprint": current_release_fingerprint,
                "service_stale": (
                    self.loaded_release_fingerprint
                    != current_release_fingerprint
                ),
                "service_started_at": self.service_started_at,
            },
            "batch_order": [
                "safety_contracts",
                "hitl_state_machine",
                "trajectory_evaluation",
                "step_model_routing",
                "agentic_rag",
                "tool_governance",
            ],
            "modules": {
                "hitl": hitl,
                "evaluation": self.evaluation_status(),
                "routing": self.routing_status(),
                "agentic_rag": self.agentic_rag_status(),
                "tool_governance": self.tool_governance_status(),
            },
            "production_write_enabled": False,
            "write_paths_enabled": [],
            "unknown_write_policy": "reconcile_required",
        }

    def discover_mcp(self, spec):
        return self.protocols.discover_mcp(spec)

    def register_mcp_tools(self, spec, discovery, **kwargs):
        return self.protocols.register_mcp_tools(
            self.tools,
            spec,
            discovery,
            **kwargs,
        )

    def discover_a2a(self, spec):
        return self.protocols.discover_a2a(spec)

    def register_a2a_provider(self, spec, discovery):
        return self.protocols.register_a2a_provider(
            self.providers,
            spec,
            discovery,
        )

    def send_a2a(self, spec, **kwargs):
        return self.protocols.send_a2a(spec, **kwargs)

    def get_a2a(self, spec, task_id):
        return self.protocols.get_a2a(spec, task_id)

    def cancel_a2a(self, spec, task_id):
        return self.protocols.cancel_a2a(spec, task_id)

    def _register_read_tools(self):
        self.tools.register(
            ToolManifest(
                tool_name="workspace.snapshot.read",
                version="1.0.0",
                required_capabilities=("workspace.read",),
                resource_domain="workspace",
                read_only=True,
                evidence_ids=("workspace_snapshot",),
            ),
            lambda intent: self.operations_agents.reader(),
        )
        self.tools.register(
            ToolManifest(
                tool_name="database.health.read",
                version="1.0.0",
                required_capabilities=("service.read",),
                resource_domain="database",
                read_only=True,
                evidence_ids=("database_health",),
            ),
            lambda intent: self.operations_agents.reader(),
        )
        self.tools.register(
            ToolManifest(
                tool_name="research.snapshot.read",
                version="1.0.0",
                required_capabilities=("research.read",),
                resource_domain="research",
                read_only=True,
            ),
            lambda intent: self.research_agents.reader(),
        )
        self.tools.register(
            ToolManifest(
                tool_name="research.batch.read",
                version="1.0.0",
                required_capabilities=(
                    "research.read",
                    "research.sandbox.write",
                ),
                resource_domain="research",
                read_only=True,
            ),
            lambda intent: self.research_batch_agents.reader(),
        )
        self.tools.register(
            ToolManifest(
                tool_name="research.douyin.extract",
                version="1.0.0",
                required_capabilities=(
                    "research.inbox.write",
                    "research.sandbox.write",
                ),
                resource_domain="research",
                read_only=False,
                checkpoints_writes=True,
            ),
            lambda intent: self.research_live_agents.extractor(
                list(intent.inputs.get("urls") or []),
                intent.inputs.get("output_dir")
                or intent.inputs.get("outputDir")
                or "",
                ocr=bool(intent.inputs.get("ocr")),
            ),
        )
        self.tools.register(
            ToolManifest(
                tool_name="research.evidence.ingest",
                version="1.0.0",
                required_capabilities=(
                    "research.read",
                    "research.inbox.write",
                    "research.sandbox.write",
                ),
                resource_domain="research",
                read_only=False,
                checkpoints_writes=True,
            ),
            lambda intent: (
                self.research_ingest_agents.service.ingest_directory(
                    intent.inputs.get("output_dir")
                    or intent.inputs.get("outputDir")
                    or ""
                )
            ),
        )
        self.tools.register(
            ToolManifest(
                tool_name="data.broker.query",
                version="1.0.0",
                required_capabilities=("research.read",),
                resource_domain="data_broker",
                read_only=True,
            ),
            lambda intent: dict(
                (
                    self.data_snapshot_agents.reader(
                        intent.inputs or {}
                    )
                    or {}
                )
            ),
        )
        self.tools.register(
            ToolManifest(
                tool_name="wiki.candidate.write",
                version="1.0.0",
                required_capabilities=(
                    "knowledge.read",
                    "knowledge.candidate.write",
                ),
                resource_domain="wiki",
                read_only=False,
                checkpoints_writes=True,
            ),
            lambda intent: self.knowledge_agents.store.propose(
                str(intent.inputs.get("page_id") or "research-latest"),
                dict(intent.inputs.get("proposal") or {}),
            ),
        )
        self.tools.register(
            ToolManifest(
                tool_name="leader.candidate.write",
                version="1.0.0",
                required_capabilities=(
                    "research.read",
                    "strategy.candidate.write",
                ),
                resource_domain="leader_sandbox",
                read_only=False,
                checkpoints_writes=True,
            ),
            lambda intent: build_leader_candidate(
                batch=intent.inputs.get("evidence") or {},
                snapshot_id=str(
                    intent.inputs.get("snapshot_id") or ""
                ),
                evidence_artifact_id=str(
                    intent.inputs.get("evidence_artifact_id") or ""
                ),
            ),
        )
        self.tools.register(
            ToolManifest(
                tool_name="leader.verify",
                version="1.0.0",
                required_capabilities=(
                    "research.read",
                    "strategy.candidate.write",
                ),
                resource_domain="leader_sandbox",
                read_only=False,
                checkpoints_writes=True,
            ),
            lambda intent: build_verification_report(
                candidate=intent.inputs.get("candidate") or {},
                candidate_artifact_id=str(
                    intent.inputs.get("candidate_artifact_id") or ""
                ),
            ),
        )
        self.tools.register(
            ToolManifest(
                tool_name="leader.ladder.context.read",
                version="1.0.0",
                required_capabilities=("research.read",),
                resource_domain="research",
                read_only=True,
            ),
            lambda intent: self.ladder_context_agents.read(
                intent.inputs or {}
            ),
        )
        self.tools.register(
            ToolManifest(
                tool_name="leader.ladder.synthesize",
                version="1.0.0",
                required_capabilities=("research.read",),
                resource_domain="research",
                read_only=False,
                checkpoints_writes=True,
            ),
            lambda intent: self.ladder_synthesis_agents.synthesize(
                dict(intent.inputs.get("context") or {})
            ),
        )
        self.tools.register(
            ToolManifest(
                tool_name="leader.ladder.verify",
                version="1.0.0",
                required_capabilities=("research.read",),
                resource_domain="research",
                read_only=True,
            ),
            lambda intent: self.ladder_verification_agents.verify(
                dict(intent.inputs.get("candidate") or {}),
                dict(intent.inputs.get("context") or {}),
            ),
        )
        self.tools.register(
            ToolManifest(
                tool_name="research.report.publish",
                version="1.0.0",
                required_capabilities=(
                    "research.read",
                    "research.report.write",
                ),
                resource_domain="research_reports",
                read_only=False,
                checkpoints_writes=True,
            ),
            lambda intent: self.ladder_publisher_agents.publish(
                dict(intent.inputs.get("candidate") or {}),
                dict(intent.inputs.get("context") or {}),
            ),
        )
        self.tools.register(
            ToolManifest(
                tool_name="etf.candidate.write",
                version="1.0.0",
                required_capabilities=(
                    "market.read",
                    "strategy.candidate.write",
                ),
                resource_domain="strategy_sandbox",
                read_only=False,
                checkpoints_writes=True,
            ),
            lambda intent: build_etf_strategy_candidate(
                self.operations_agents.reader()
            ),
        )
        self.tools.register(
            ToolManifest(
                tool_name="stock.candidate.write",
                version="1.0.0",
                required_capabilities=(
                    "market.read",
                    "portfolio.read",
                    "strategy.candidate.write",
                ),
                resource_domain="strategy_sandbox",
                read_only=False,
                checkpoints_writes=True,
            ),
            lambda intent: build_stock_strategy_candidate(
                self.operations_agents.reader()
            ),
        )
        self.tools.register(
            ToolManifest(
                tool_name="etf.verify",
                version="1.0.0",
                required_capabilities=(
                    "market.read",
                    "strategy.candidate.write",
                ),
                resource_domain="strategy_sandbox",
                read_only=False,
                checkpoints_writes=True,
            ),
            lambda intent: build_strategy_verification_report(
                intent.inputs.get("candidate") or {},
                str(
                    intent.inputs.get("candidate_artifact_id")
                    or ""
                ),
                "etf",
            ),
        )
        self.tools.register(
            ToolManifest(
                tool_name="stock.verify",
                version="1.0.0",
                required_capabilities=(
                    "market.read",
                    "portfolio.read",
                    "strategy.candidate.write",
                ),
                resource_domain="strategy_sandbox",
                read_only=False,
                checkpoints_writes=True,
            ),
            lambda intent: build_strategy_verification_report(
                intent.inputs.get("candidate") or {},
                str(
                    intent.inputs.get("candidate_artifact_id")
                    or ""
                ),
                "stock",
            ),
        )

    def _now(self):
        return datetime.now().astimezone().isoformat(timespec="seconds")

    def _lease_until(self, seconds=300):
        return (
            datetime.now().astimezone()
            + timedelta(seconds=seconds)
        ).isoformat(timespec="seconds")

    def _checkpoint(
        self,
        run_id,
        node,
        phase,
        status,
        **payload
    ):
        return self.store.append_event(run_id, {
            "kind": "checkpoint",
            "summary": "{}:{} {}".format(
                node.node_id,
                phase,
                status,
            ),
            "payload": {
                "checkpoint_id": "cp_" + uuid.uuid4().hex,
                "node_id": node.node_id,
                "agent_id": node.agent_id,
                "attempt": int(node.attempt or 0),
                "phase": str(phase),
                "status": str(status),
                "idempotency_key": stable_hash({
                    "run_id": run_id,
                    "node_id": node.node_id,
                    "attempt": int(node.attempt or 0),
                    "objective": node.objective,
                }),
                **dict(payload or {}),
            },
        })

    def _lease_run(self, run, phase=None):
        return replace(
            run,
            execution_owner=self.execution_owner,
            heartbeat_at=self._now(),
            lease_expires_at=self._lease_until(),
            workflow_phase=(
                str(phase or run.workflow_phase or "running")
            ),
            updated_at=self._now(),
        )

    def _is_stopped(self):
        if (self.store.root / "EMERGENCY_STOP").exists():
            self._stopped = True
        return self._stopped

    def _cancel_for_emergency(self, run):
        terminal = {"succeeded", "failed", "cancelled"}
        nodes = [
            node if node.execution_status in terminal else replace(
                node,
                execution_status="cancelled",
                error_code="emergency_stop",
                error_message="全局急停已阻止后续节点",
                updated_at=self._now(),
            )
            for node in run.nodes
        ]
        run = replace(
            run,
            status="cancelled",
            execution_status="cancelled",
            nodes=nodes,
            terminal_reason="emergency_stop",
            updated_at=self._now(),
        )
        self.store.save_run(run)
        self.store.append_event(run.run_id, {
            "kind": "run.emergency_stopped",
            "summary": "全局急停已取消未提交节点",
        })
        return run

    def _grants(self, values):
        result = []
        for value in values or ():
            if isinstance(value, CapabilityGrant):
                result.append(value)
            elif isinstance(value, dict):
                payload = {
                    key: item
                    for key, item in value.items()
                    if key != "schema_version"
                }
                result.append(CapabilityGrant(**payload))
            else:
                result.append(CapabilityGrant(str(value), "*"))
        return tuple(result)

    def _primary_tool(self, node):
        declared = str(
            (node.contract or {}).get("primary_tool") or ""
        ).strip()
        if declared:
            return declared
        if node.agent_id == "operations_agent":
            return "workspace.snapshot.read"
        if node.agent_id == "research_agent":
            if node.task_type == "research_live":
                return "research.douyin.extract"
            if node.task_type == "research_batch":
                return "research.batch.read"
            if node.task_type == "research_ingest":
                return "research.evidence.ingest"
            return "research.snapshot.read"
        if node.agent_id == "leader_strategy_agent":
            return "leader.candidate.write"
        if node.agent_id == "leader_verification_agent":
            return "leader.verify"
        if node.agent_id == "ladder_synthesis_agent":
            if node.task_type == "leader_ladder_context":
                return "leader.ladder.context.read"
            return "leader.ladder.synthesize"
        if node.agent_id == "ladder_verification_agent":
            return "leader.ladder.verify"
        if node.agent_id == "ladder_publisher_agent":
            return "research.report.publish"
        if node.agent_id == "etf_strategy_agent":
            return "etf.candidate.write"
        if node.agent_id == "etf_verification_agent":
            return "etf.verify"
        if node.agent_id == "stock_strategy_agent":
            return "stock.candidate.write"
        if node.agent_id == "stock_verification_agent":
            return "stock.verify"
        if node.agent_id == "main_agent":
            return "workspace.snapshot.read"
        if node.agent_id == "knowledge_agent":
            if node.task_type == "data_snapshot":
                return "data.broker.query"
            return "wiki.candidate.write"
        return "fake.progress"

    def _security_gate(self, run_id, node):
        if self.security_mode == "off":
            return None
        contract = node.contract
        requested = self._grants(
            contract.get("capabilities") or ()
        )
        request = PolicyRequest(
            run_id=run_id,
            node_id=node.node_id,
            agent_id=node.agent_id,
            tool_name=self._primary_tool(node),
            requested_capabilities=requested,
            risk_class=str(
                contract.get("risk_class") or "read_only"
            ),
            mode=self.security_mode,
            governance_scope=str(
                contract.get("governance_scope") or ""
            ),
            dry_run=bool(contract.get("dry_run_required")),
            plan_hash=str(contract.get("plan_hash") or ""),
            release_id=str(contract.get("release_id") or ""),
            approval_id=str(
                contract.get("required_approval_id") or ""
            ),
        )
        approval = None
        if request.approval_id:
            try:
                approval = self.approvals.get(request.approval_id)
            except Exception:
                approval = None
        decision = self.policy.evaluate(
            request,
            approval=approval,
        )
        self.store.append_event(run_id, {
            "kind": "policy.decision",
            "summary": decision.reason_text,
            "payload": {
                "node_id": node.node_id,
                "agent_id": node.agent_id,
                "tool_name": request.tool_name,
                "governance_scope": request.governance_scope,
                "decision": decision.to_dict(),
                "security_mode": self.security_mode,
            },
        })
        if decision.decision in {
            "deny",
            "deny_unknown",
            "require_user_confirmation",
        }:
            hitl_task_id = ""
            if decision.decision == "require_user_confirmation":
                hitl_task_id = self._ensure_hitl_request(
                    run_id,
                    node,
                    request,
                )
            return {
                "execution_status": "paused",
                "reason_code": decision.reason_code,
                "reason_text": decision.reason_text,
                "hitl_task_id": hitl_task_id,
            }
        if decision.decision == "dry_run_only":
            names = {
                item.capability
                for item in request.requested_capabilities
            }
            isolated_safe = (
                bool(names)
                and names.issubset(
                    READ_ONLY_CAPABILITIES | SANDBOX_CAPABILITIES
                )
                and bool(names & SANDBOX_CAPABILITIES)
            )
            if names & HIGH_RISK_CAPABILITIES or not isolated_safe:
                return {
                    "execution_status": "paused",
                    "reason_code": "shadow_side_effect_blocked",
                    "reason_text": decision.reason_text,
                    "hitl_task_id": "",
                }
        if self.security_mode != "enforce":
            return None
        return None

    def _ensure_hitl_request(self, run_id, node, request):
        contract = dict(node.contract or {})
        matching = [
            task for task in self.hitl_store.list_tasks()
            if task.run_id == str(run_id)
            and task.node_id == str(node.node_id)
            and task.plan_hash == str(request.plan_hash or "")
        ]
        if matching:
            return matching[0].task_id
        checkpoint_id = "cp_approval_" + stable_hash({
            "run_id": run_id,
            "node_id": node.node_id,
            "plan_hash": request.plan_hash,
            "approval_id": request.approval_id,
        })[:20]
        self.store.append_event(run_id, {
            "kind": "checkpoint",
            "summary": "审批中断已冻结检查点",
            "payload": {
                "checkpoint_id": checkpoint_id,
                "node_id": node.node_id,
                "agent_id": node.agent_id,
                "phase": "approval",
                "status": "awaiting_user",
                "plan_hash": request.plan_hash,
                "approval_id": request.approval_id,
            },
        })
        inputs = dict(contract.get("inputs") or {})
        domains = list(contract.get("resource_domains") or ())
        effect_id = "effect_" + stable_hash({
            "run_id": run_id,
            "node_id": node.node_id,
            "tool_name": request.tool_name,
            "inputs": inputs,
        })[:20]
        side_effect = PendingSideEffect(
            effect_id=effect_id,
            tool_name=request.tool_name,
            resource_domain=str(domains[0] if domains else "unknown"),
            input_hash=stable_hash(inputs),
            idempotency_key="side_" + stable_hash({
                "effect_id": effect_id,
                "plan_hash": request.plan_hash,
            })[:24],
            compensating_action=self._resolve_compensation(
                request.tool_name,
                str(domains[0] if domains else "unknown"),
                inputs,
                request.plan_hash,
            ),
        )
        task = self.hitl.request(
            run_id=run_id,
            node_id=node.node_id,
            approval_id=request.approval_id,
            plan_hash=request.plan_hash,
            checkpoint_id=checkpoint_id,
            side_effect=side_effect,
            expires_at=(
                str(contract.get("deadline") or "")
                or (
                    datetime.now().astimezone()
                    + timedelta(minutes=15)
                ).isoformat(timespec="seconds")
            ),
        )
        return task.task_id

    def _resolve_compensation(
        self,
        tool_name,
        resource_domain,
        inputs,
        plan_hash,
    ):
        resolver = self.compensation_resolver
        if resolver is None:
            return None
        try:
            return resolver(
                str(tool_name),
                str(resource_domain),
                dict(inputs or {}),
                str(plan_hash or ""),
            )
        except Exception:
            return None

    def _hitl_task_for_node(self, run_id, node_id):
        matches = [
            task
            for task in self.hitl_store.list_tasks()
            if task.run_id == str(run_id)
            and task.node_id == str(node_id)
        ]
        return matches[0] if matches else None

    def _prepare_hitl_resume(self, run_id, nodes):
        prepared = []
        for node in nodes:
            if node.error_code != "approval_required":
                prepared.append(node)
                continue
            task = self._hitl_task_for_node(run_id, node.node_id)
            if task is None:
                raise HITLTransitionError("task_not_found")
            if task.state == "approved":
                owner_id = (
                    "engine:"
                    + str(run_id)
                    + ":"
                    + task.task_id
                    + ":"
                    + uuid.uuid4().hex[:12]
                )
                task = self.hitl.resume(
                    task.task_id,
                    owner_id=owner_id,
                    lease_seconds=120,
                )
            elif task.state != "resuming":
                raise HITLTransitionError("task_not_resumable")
            prepared.append(replace(
                node,
                progress={
                    **node.progress,
                    "hitl_task_id": task.task_id,
                    "hitl_lease_id": task.lease_id,
                },
            ))
        return prepared

    def _activate_hitl_execution(self, node):
        task_id = str(node.progress.get("hitl_task_id") or "")
        lease_id = str(node.progress.get("hitl_lease_id") or "")
        if not task_id:
            task = self._hitl_task_for_node(
                node.parent_run_id,
                node.node_id,
            )
            if task is None:
                return None
            task_id = task.task_id
            lease_id = task.lease_id
        task = self.hitl_store.get(task_id)
        if task.state != "resuming":
            raise HITLTransitionError("task_not_resumable")
        if not lease_id or task.lease_id != lease_id:
            raise HITLTransitionError("lease_required")
        task = self.hitl.mark_executing(
            task_id,
            lease_id=lease_id,
        )
        if task.approval_id:
            self.approvals.consume(task.approval_id)
        return {
            "hitl_task_id": task_id,
            "hitl_lease_id": lease_id,
        }

    def _finish_hitl_verification(self, node, error_code=""):
        task_id = str(node.progress.get("hitl_task_id") or "")
        lease_id = str(node.progress.get("hitl_lease_id") or "")
        if not task_id:
            return
        if error_code:
            task = self.hitl_store.get(task_id)
            if task.state in {"executing", "verifying"}:
                self.hitl.mark_unknown(
                    task_id,
                    lease_id=lease_id,
                    reason=error_code,
                )
            return
        task = self.hitl_store.get(task_id)
        if task.state == "executing":
            self.hitl.mark_verifying(task_id, lease_id=lease_id)
        self.hitl.mark_completed(
            task_id,
            lease_id=lease_id,
            result={
                "node_id": node.node_id,
                "status": "succeeded",
            },
        )

    def create_run(self, scenario_id, idempotency_key, inputs=None):
        if self._is_stopped():
            raise ValueError("supervisor_emergency_stopped")
        idempotency = self.store.idempotency()
        if idempotency_key in idempotency:
            return self.store.load_run(idempotency[idempotency_key])
        scenario = demo.load_scenario(scenario_id)
        run_id = "run_" + uuid.uuid4().hex
        nodes = []
        parent_capabilities = self._grants(
            scenario.get("parent_capabilities")
            or scenario.get("parent_permissions")
            or ()
        )
        parent_tools = tuple(scenario.get("parent_tools") or ())
        for item in scenario["nodes"]:
            task_type = str(item.get("task_type") or "")
            card = self.registry.get_for_task(
                item["agent_id"],
                task_type,
            )
            node_budget = self._node_budget(
                card.budget,
                item.get("budget"),
            )
            capabilities = self._grants(
                item.get("capabilities") or card.capabilities
            )
            allowed_tools = tuple(
                item.get("allowed_tools") or card.allowed_tools
            )
            child_run_id = "run_child_" + uuid.uuid4().hex
            contract = models.TaskContract(
                contract_id="contract_" + uuid.uuid4().hex,
                parent_run_id=run_id,
                child_run_id=child_run_id,
                agent_id=item["agent_id"],
                agent_version=card.version,
                objective=item["objective"],
                task_type=task_type,
                governance_scope=(
                    str(item.get("governance_scope") or "")
                    or card.governance_scope
                ),
                allowed_tools=allowed_tools,
                inputs=dict(inputs or {}),
                capabilities=capabilities,
                input_schema=str(item.get("input_schema") or ""),
                input_schema_hash=str(item.get("input_schema_hash") or ""),
                output_schema=str(item.get("output_schema") or ""),
                risk_class=str(
                    item.get("risk_class")
                    or card.risk_profile
                    or "read_only"
                ),
                approval_policy=str(item.get("approval_policy") or "none"),
                required_approval_id=str(
                    item.get("required_approval_id") or ""
                ),
                plan_hash=str(item.get("plan_hash") or ""),
                release_id=str(item.get("release_id") or ""),
                data_as_of=str(item.get("data_as_of") or ""),
                resource_domains=tuple(item.get("resource_domains") or ()),
                dry_run_required=bool(item.get("dry_run_required")),
                acceptance_criteria=tuple(
                    item.get("acceptance_criteria")
                    or ("完成模拟任务",)
                ),
                required_artifacts=tuple(
                    item.get("required_artifacts") or []
                ),
                budget=node_budget,
            )
            contracts.validate_contract(
                contract,
                parent_capabilities,
                parent_tools=parent_tools or None,
                card=card,
            )
            nodes.append(models.TaskNode(
                node_id=item["node_id"],
                parent_run_id=run_id,
                child_run_id=child_run_id,
                agent_id=item["agent_id"],
                objective=item["objective"],
                task_type=str(item.get("task_type") or ""),
                depends_on=tuple(item.get("depends_on") or []),
                required_artifacts=tuple(
                    item.get("required_artifacts") or []
                ),
                contract=contract.to_dict(),
                workflow_phase="plan",
                created_at=self._now(),
                updated_at=self._now(),
            ))
        contracts.validate_task_graph(nodes)
        run = models.SupervisorRun(
            run_id=run_id,
            scenario_id=scenario_id,
            scenario_hash=stable_hash(scenario),
            idempotency_key=idempotency_key,
            goal=scenario["goal"],
            workflow_phase="planned",
            created_at=self._now(),
            updated_at=self._now(),
            nodes=nodes,
        )
        idempotency[idempotency_key] = run_id
        self.store.save_idempotency(idempotency)
        self.store.save_run(run)
        self.store.append_event(run_id, {
            "kind": "run.created",
            "summary": "创建 Super-Agent 任务",
        })
        self._observe_run(run_id, "created", kind="run")
        return run

    @staticmethod
    def _node_budget(default_budget, override):
        if override is None:
            return default_budget
        if not isinstance(override, dict):
            raise ValueError("invalid_node_budget")
        allowed = {
            "max_seconds",
            "max_attempts",
            "max_model_calls",
            "max_parallel_tools",
        }
        unknown = sorted(set(override) - allowed)
        if unknown:
            raise ValueError(
                "invalid_node_budget_field:" + ",".join(unknown)
            )
        payload = default_budget.to_dict()
        payload.pop("schema_version", None)
        for key, value in override.items():
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(
                    "invalid_node_budget_value:" + key
                )
            minimum = 0 if key == "max_model_calls" else 1
            if value < minimum:
                raise ValueError(
                    "invalid_node_budget_value:" + key
                )
            payload[key] = value
        return models.AgentBudget(**payload)

    def _save_node_result(self, run, node_id, result):
        nodes = []
        for node in run.nodes:
            if node.node_id == node_id:
                phase = node.workflow_phase
                node = replace(
                    node,
                    status="succeeded",
                    execution_status="succeeded",
                    workflow_phase=models.require_phase_transition(
                        phase,
                        "done",
                    ),
                    progress={
                        **node.progress,
                        "current_step": node.objective + "完成",
                    },
                    result=result,
                    updated_at=self._now(),
                )
            nodes.append(node)
        return replace(run, nodes=nodes, updated_at=self._now())

    def _replace_node(self, run, updated):
        return replace(
            run,
            nodes=[
                updated if node.node_id == updated.node_id else node
                for node in run.nodes
            ],
            updated_at=self._now(),
        )

    def _execute_node(self, node, upstream=None):
        signatures = {}
        result = {}
        started_monotonic = time.monotonic()
        budget = max(
            1.0,
            float(
                (node.contract.get("budget") or {}).get(
                    "max_seconds"
                )
                or 60
            ),
        )
        if node.task_type == "tool_loop_readonly":
            runtime = self.tool_loop_agents
        elif node.agent_id == "operations_agent":
            runtime = self.operations_agents
        elif node.agent_id == "general_agent":
            runtime = self.general_agents
        elif node.agent_id == "panel_agent":
            runtime = self.panel_agents
        elif node.agent_id == "research_agent":
            if node.task_type == "research_live":
                runtime = self.research_live_agents
            elif node.task_type == "research_batch":
                runtime = self.research_batch_agents
            elif node.task_type == "research_ingest":
                runtime = self.research_ingest_agents
            else:
                runtime = self.research_agents
        elif node.agent_id == "leader_strategy_agent":
            runtime = self.leader_agents
        elif node.agent_id == "leader_verification_agent":
            runtime = self.leader_verifiers
        elif node.agent_id == "ladder_synthesis_agent":
            if node.task_type == "leader_ladder_context":
                runtime = self.ladder_context_agents
            else:
                runtime = self.ladder_synthesis_agents
        elif node.agent_id == "ladder_verification_agent":
            runtime = self.ladder_verification_agents
        elif node.agent_id == "ladder_publisher_agent":
            runtime = self.ladder_publisher_agents
        elif node.agent_id == "etf_strategy_agent":
            runtime = self.etf_strategy_agents
        elif node.agent_id == "etf_verification_agent":
            runtime = self.etf_verifiers
        elif node.agent_id == "stock_strategy_agent":
            runtime = self.stock_strategy_agents
        elif node.agent_id == "stock_verification_agent":
            runtime = self.stock_verifiers
        elif node.agent_id == "repair_agent":
            runtime = self.repair_agents
        elif node.agent_id == "repair_verification_agent":
            runtime = self.repair_verifiers
        elif node.agent_id == "main_agent":
            runtime = (
                self.repair_summaries
                if node.task_type == "repair_summary"
                else self.main_summarizers
            )
        elif node.agent_id == "knowledge_agent":
            if node.task_type == "data_snapshot":
                runtime = self.data_snapshot_agents
            else:
                runtime = self.knowledge_agents
        else:
            runtime = self.fake_agents
        runtime_contract = {
            "objective": node.objective,
            "run_id": node.child_run_id,
            "task_type": node.task_type,
            "inputs": node.contract.get("inputs") or {},
            "upstream": dict(upstream or {}),
            "attempt": int(node.attempt or 0),
            "checkpoint_phase": "execute",
        }
        self._checkpoint(
            node.parent_run_id,
            node,
            "execute",
            "started",
            budget_seconds=budget,
        )
        for event in runtime.run(
            node.agent_id,
            runtime_contract,
        ):
            if event.get("error"):
                error = event["error"]
                self._checkpoint(
                    node.parent_run_id,
                    node,
                    "execute",
                    "error",
                    error_code=str(error.get("code") or ""),
                )
                return node, {
                    "action": "pause",
                    "execution_status": "paused",
                    "reason_code": error["code"],
                    "reason_text": error["message"],
                    "recoverable": False,
                }, {}
            if event.get("permission_request"):
                self._checkpoint(
                    node.parent_run_id,
                    node,
                    "execute",
                    "denied",
                    error_code="permission_denied",
                )
                return node, {
                    "action": "pause",
                    "execution_status": "paused",
                    "reason_code": "permission_denied",
                    "reason_text": "权限请求被拒绝",
                    "recoverable": False,
                }, {}
            signature = event.get("progress_signature", "")
            signatures[signature] = signatures.get(signature, 0) + 1
            elapsed = time.monotonic() - started_monotonic
            heartbeat = event.get("heartbeat_at") or self._now()
            progress = event.get("last_progress_at") or heartbeat
            self._checkpoint(
                node.parent_run_id,
                node,
                "execute",
                "progress",
                current_step=str(
                    event.get("current_step") or ""
                ),
                progress_signature=signature,
                elapsed_seconds=round(elapsed, 3),
            )
            event_result = event.get("result")
            if isinstance(event_result, dict) and event_result:
                if elapsed >= budget:
                    self._checkpoint(
                        node.parent_run_id,
                        node,
                        "execute",
                        "late_success",
                        budget_seconds=budget,
                        elapsed_seconds=round(elapsed, 3),
                        warning_code=(
                            "budget_exceeded_late_completion"
                        ),
                    )
                result = event_result
                break
            decision = self.monitor.evaluate(
                MonitorObservation(
                    node_id=node.node_id,
                    risk_level=str(
                        node.contract.get("risk_class")
                        or "read_only"
                    ),
                    heartbeat_at=heartbeat,
                    last_progress_at=progress,
                    progress_signature=signature,
                    repeat_count=signatures[signature],
                    elapsed_seconds=int(elapsed),
                    max_seconds=int(budget),
                ),
                datetime.now().astimezone(),
            )
            if decision.action == "pause":
                self._checkpoint(
                    node.parent_run_id,
                    node,
                    "execute",
                    decision.execution_status,
                    error_code=decision.reason_code,
                    elapsed_seconds=round(elapsed, 3),
                )
                return node, decision.to_dict(), {}
        self._checkpoint(
            node.parent_run_id,
            node,
            "verify",
            "ready",
            elapsed_seconds=round(
                time.monotonic() - started_monotonic,
                3,
            ),
        )
        return node, None, result

    def run_to_completion(self, run_id):
        run = self.store.load_run(run_id)
        if self._is_stopped():
            return self._cancel_for_emergency(run)
        run = self._lease_run(
            replace(
                run,
                status="running",
                execution_status="running",
                workflow_phase="execute",
            ),
            "execute",
        )
        self.store.save_run(run)
        executor = ThreadPoolExecutor(max_workers=2)
        try:
            while True:
                if self._is_stopped():
                    return self._cancel_for_emergency(run)
                completed = {
                    node.node_id for node in run.nodes
                    if node.execution_status == "succeeded"
                }
                ready = [
                    node for node in run.nodes
                    if node.execution_status == "queued"
                    and set(node.depends_on).issubset(completed)
                ]
                if not ready:
                    break
                ready.sort(key=lambda node: node.node_id)
                batch = ready[:2]
                security_pause = None
                for node in batch:
                    pause = self._security_gate(run_id, node)
                    if pause:
                        security_pause = (node, pause)
                        break
                if security_pause:
                    node, pause = security_pause
                    run = self._update_node_control(
                        run,
                        node.node_id,
                        pause["execution_status"],
                        pause["reason_code"],
                        pause["reason_text"],
                    )
                    run = self._finalize_run_state(run)
                    self.store.save_run(run)
                    return run
                for index, node in enumerate(batch):
                    try:
                        activation = self._activate_hitl_execution(node)
                    except HITLTransitionError as exc:
                        run = self._update_node_control(
                            run,
                            node.node_id,
                            "paused",
                            str(exc.code),
                            "审批恢复租约校验失败",
                        )
                        run = self._finalize_run_state(
                            run,
                            terminal_reason=str(exc.code),
                        )
                        self.store.save_run(run)
                        return run
                    if activation:
                        node = replace(
                            node,
                            progress={
                                **node.progress,
                                **activation,
                            },
                        )
                        batch[index] = node
                        run = self._replace_node(run, node)
                futures = {}
                for node in batch:
                    if self._is_stopped():
                        return self._cancel_for_emergency(run)
                    node = replace(
                        node,
                        status="running",
                        execution_status="running",
                        workflow_phase="execute",
                        updated_at=self._now(),
                    )
                    run = self._replace_node(run, node)
                    self.store.append_event(run_id, {
                        "kind": "node.started",
                        "summary": "启动" + node.objective,
                        "payload": {"node_id": node.node_id},
                    })
                    self._checkpoint(
                        run_id,
                        node,
                        "execute",
                        "dispatched",
                    )
                    upstream = {
                        dependency: item.result
                        for dependency, item in {
                            candidate.node_id: candidate
                            for candidate in run.nodes
                        }.items()
                        if dependency in node.depends_on
                        and item.execution_status == "succeeded"
                    }
                    futures[executor.submit(
                        self._execute_node,
                        node,
                        upstream,
                    )] = node
                run = self._lease_run(run)
                self.store.save_run(run)
                pending_decision = None
                for future in as_completed(futures):
                    node = futures[future]
                    try:
                        finished_node, decision, result = future.result()
                    except Exception as exc:
                        finished_node = node
                        decision = {
                            "action": "pause",
                            "execution_status": "failed",
                            "reason_code": "node_execution_exception",
                            "reason_text": (
                                type(exc).__name__ + ":" + str(exc)[:120]
                            ),
                            "recoverable": False,
                        }
                        result = {}
                    node = finished_node
                    if decision:
                        self._finish_hitl_verification(
                            node,
                            error_code=decision["reason_code"],
                        )
                        run = self._update_node_control(
                            run,
                            node.node_id,
                            decision["execution_status"],
                            decision["reason_code"],
                            decision["reason_text"],
                        )
                        event_kind = (
                            "monitor.permission_denied"
                            if decision["reason_code"]
                            == "permission_denied"
                            else "monitor.suspected_stuck"
                        )
                        self.store.append_event(run_id, {
                            "kind": event_kind,
                            "summary": decision["reason_text"],
                            "payload": {
                                "node_id": node.node_id,
                                **decision,
                            },
                        })
                        if pending_decision is None:
                            pending_decision = (
                                node,
                                decision,
                            )
                        self.store.save_run(run)
                        continue
                    self._checkpoint(
                        run_id,
                        node,
                        "verify",
                        "started",
                    )
                    node = replace(
                        node,
                        workflow_phase=models.require_phase_transition(
                            node.workflow_phase,
                            "verify",
                        ),
                        updated_at=self._now(),
                    )
                    run = self._replace_node(run, node)
                    artifact = self.artifacts.publish(
                        artifact_type=result.get(
                            "artifact_type",
                            "demo_result",
                        ),
                        producer_agent=node.agent_id,
                        producer_run=node.child_run_id,
                        content=result.get("artifact_content") or result,
                        evidence_refs=result.get("evidence_refs") or [],
                        permissions=tuple(sorted({
                            str(item.get("capability") or "")
                            for item in (
                                node.contract.get("capabilities") or []
                            )
                            if item.get("capability")
                        })),
                    )
                    run = self._save_node_result(
                        run,
                        node.node_id,
                        {**result, "artifact": artifact},
                    )
                    self._finish_hitl_verification(node)
                    self._checkpoint(
                        run_id,
                        node,
                        "verify",
                        "passed",
                    )
                    self.store.append_event(run_id, {
                        "kind": "node.succeeded",
                        "summary": node.objective + "完成",
                        "payload": {"node_id": node.node_id},
                    })
                    run = self._lease_run(run)
                    self.store.save_run(run)
                if pending_decision:
                    run = self._finalize_run_state(
                        run,
                        terminal_reason=(
                            pending_decision[1].get("reason_code")
                            or ""
                        ),
                    )
                    self.store.save_run(run)
                    return run
        finally:
            executor.shutdown(wait=True)
        run = self._finalize_run_state(run)
        if run.status == "succeeded":
            self.store.save_run(run)
            self.store.append_event(run_id, {
                "kind": "run.succeeded",
                "summary": "Super-Agent 任务完成",
            })
            self._observe_run(run_id, "succeeded", kind="run")
        else:
            self.store.save_run(run)
            self._observe_run(run_id, run.status, kind="run")
        return run

    def agent_catalog(self):
        runs = self.store.list_runs(limit=100)
        replay_statuses = {}
        diffs_root = (
            self.store.root / "strategy_sandbox" / "diffs"
        )
        try:
            paths = sorted(
                diffs_root.glob("*.json"),
                key=lambda path: path.stat().st_mtime,
            )
        except Exception:
            paths = []
        for path in paths:
            try:
                payload = json.loads(
                    path.read_text(encoding="utf-8")
                )
            except Exception:
                continue
            snapshot_id = str(
                payload.get("source_snapshot_id") or ""
            )
            status = str(payload.get("status") or "")
            if snapshot_id.startswith("etf_"):
                replay_statuses["etf"] = status
            elif snapshot_id.startswith("stock_"):
                replay_statuses["stock"] = status
        return build_agent_catalog(
            self.registry,
            runs,
            runtime_kinds=self.runtime_kinds,
            replay_statuses=replay_statuses,
        )

    def replay_strategy(self, candidate_artifact_id):
        artifact = self.artifacts.read(
            str(candidate_artifact_id)
        )
        content = artifact.get("content") or {}
        if content.get("asset_class") not in {"etf", "stock"}:
            raise ValueError("strategy_candidate_required")
        report = self.strategy_replay.replay(
            content,
            run_id="replay_" + str(candidate_artifact_id),
        )
        manifest = self.artifacts.publish(
            artifact_type="strategy_diff_report",
            producer_agent="strategy_replay",
            producer_run=str(candidate_artifact_id),
            content=report,
            evidence_refs=[str(candidate_artifact_id)],
            permissions=(
                "market.read",
                "strategy.candidate.write",
            ),
        )
        return {
            "ok": True,
            "report": report,
            "artifact": manifest,
        }

    def _update_node_control(
        self,
        run,
        node_id,
        execution_status,
        error_code,
        error_message,
    ):
        nodes = []
        for node in run.nodes:
            if node.node_id == node_id:
                phase = (
                    "reconcile"
                    if execution_status == "reconcile_required"
                    else node.workflow_phase
                )
                node = replace(
                    node,
                    status=execution_status,
                    execution_status=execution_status,
                    workflow_phase=phase,
                    error_code=error_code,
                    error_message=error_message,
                    updated_at=self._now(),
                )
            nodes.append(node)
        return replace(
            run,
            execution_status=execution_status,
            nodes=nodes,
            updated_at=self._now(),
        )

    def _finalize_run_state(self, run, terminal_reason=""):
        statuses = {
            str(node.execution_status)
            for node in run.nodes
        }
        if statuses and statuses == {"succeeded"}:
            return self._lease_run(
                replace(
                    run,
                    status="succeeded",
                    execution_status="succeeded",
                    workflow_phase="completed",
                    terminal_reason="",
                ),
                "completed",
            )
        if any(
            node.error_code in {
                "confirmation_required",
                "approval_required",
            }
            for node in run.nodes
        ):
            status = "waiting_confirmation"
            execution_status = "paused"
        elif "reconcile_required" in statuses:
            status = "paused"
            execution_status = "reconcile_required"
        elif "suspected_stuck" in statuses:
            status = "paused"
            execution_status = "suspected_stuck"
        elif "timed_out" in statuses:
            status = "paused"
            execution_status = "timed_out"
        elif "paused" in statuses or "waiting_confirmation" in statuses:
            status = "paused"
            execution_status = "paused"
        elif statuses & {
            "failed",
        }:
            status = "failed"
            execution_status = "failed"
        elif "cancelled" in statuses:
            status = "cancelled"
            execution_status = "cancelled"
        elif statuses & {"queued", "running"}:
            status = "paused"
            execution_status = "paused"
            terminal_reason = terminal_reason or "no_ready_nodes"
        else:
            status = "failed"
            execution_status = "failed"
            terminal_reason = terminal_reason or "no_terminal_state"
        return self._lease_run(
            replace(
                run,
                status=status,
                execution_status=execution_status,
                workflow_phase=(
                    "reconcile"
                    if execution_status == "reconcile_required"
                    else status
                ),
                terminal_reason=str(terminal_reason or ""),
            ),
            (
                "reconcile"
                if execution_status == "reconcile_required"
                else status
            ),
        )

    def cancel(self, run_id):
        run = self.store.load_run(run_id)
        self._cancel_hitl_for_run(run_id)
        terminal = {"succeeded", "failed", "cancelled"}
        nodes = [
            node if node.execution_status in terminal else replace(
                node,
                execution_status="cancelled",
            )
            for node in run.nodes
        ]
        run = replace(
            run,
            status="cancelled",
            execution_status="cancelled",
            workflow_phase="cancelled",
            nodes=nodes,
            terminal_reason="user_cancelled",
            updated_at=self._now(),
        )
        self.store.save_run(run)
        self._observe_run(run_id, "cancelled", kind="run")
        self._observe_control(run_id, "cancel")
        return run

    def _cancel_hitl_for_run(self, run_id):
        for task in self.hitl_store.list_tasks():
            if task.run_id != str(run_id):
                continue
            if task.state in {"requested", "checkpointed", "awaiting_user", "approved", "resuming"}:
                target = "cancelled"
            elif task.state in {"executing", "verifying"}:
                target = "reconcile_required"
            else:
                continue
            self.hitl_store.transition(
                task.task_id,
                target,
                actor="user",
                reason="run_cancelled",
                expected_lease_id=task.lease_id,
            )

    def resume(self, run_id):
        if self._is_stopped():
            raise ValueError("supervisor_emergency_stopped")
        run = self.store.load_run(run_id)
        nodes = [
            replace(
                node,
                execution_status=(
                    "queued"
                    if node.execution_status in {
                        "paused",
                        "suspected_stuck",
                    }
                    else node.execution_status
                ),
                workflow_phase=(
                    "plan"
                    if node.execution_status in {
                        "paused",
                        "suspected_stuck",
                    }
                    else node.workflow_phase
                ),
            )
            for node in run.nodes
        ]
        nodes = self._prepare_hitl_resume(run_id, nodes)
        run = replace(
            run,
            status="running",
            execution_status="running",
            workflow_phase="execute",
            recovered_from_checkpoint=True,
            nodes=nodes,
            updated_at=self._now(),
        )
        self.store.save_run(run)
        self._observe_control(run_id, "resume")
        return self.run_to_completion(run_id)

    def retry_node(self, run_id, node_id):
        if self._is_stopped():
            raise ValueError("supervisor_emergency_stopped")
        run = self.store.load_run(run_id)
        target = next(
            (
                node for node in run.nodes
                if node.node_id == node_id
            ),
            None,
        )
        if target is None:
            raise KeyError("node_not_found")
        max_attempts = max(
            1,
            int(
                (target.contract.get("budget") or {}).get(
                    "max_attempts"
                )
                or 1
            ),
        )
        if int(target.attempt or 0) + 1 >= max_attempts:
            raise ValueError("supervisor_retry_budget_exhausted")
        reset_ids = {node_id}
        changed = True
        while changed:
            changed = False
            for node in run.nodes:
                if (
                    node.node_id not in reset_ids
                    and set(node.depends_on) & reset_ids
                ):
                    reset_ids.add(node.node_id)
                    changed = True
        reset_found = False
        nodes = []
        for node in run.nodes:
            if node.node_id in reset_ids:
                if node.node_id == node_id:
                    reset_found = True
                node = replace(
                    node,
                    status="queued",
                    execution_status="queued",
                    workflow_phase="plan",
                    attempt=(
                        node.attempt + 1
                        if node.node_id == node_id
                        else node.attempt
                    ),
                    error_code="",
                    error_message="",
                    progress={},
                    result={},
                    updated_at=self._now(),
                )
            nodes.append(node)
        if not reset_found:
            raise KeyError("node_not_found")
        run = replace(
            run,
            status="running",
            execution_status="running",
            workflow_phase="execute",
            nodes=nodes,
            updated_at=self._now(),
        )
        self.store.save_run(run)
        self._observe_control(run_id, "retry")
        return self.run_to_completion(run_id)

    def recover_stale_runs(self, stale_after_seconds=300):
        now = datetime.now().astimezone()
        recovered = 0
        for run in self.store.load_all_runs():
            if run.status != "running":
                continue
            updated_at = str(run.updated_at or run.created_at or "")
            try:
                parsed = datetime.fromisoformat(updated_at)
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=now.tzinfo)
                age = (now - parsed).total_seconds()
            except ValueError:
                age = float("inf")
            if age < max(0, float(stale_after_seconds or 0)):
                continue
            nodes = []
            affected = False
            terminal_node_statuses = {
                "succeeded",
                "failed",
                "cancelled",
                "reconcile_required",
            }
            for node in run.nodes:
                if node.execution_status not in terminal_node_statuses:
                    node = replace(
                        node,
                        status="paused",
                        execution_status="reconcile_required",
                        workflow_phase="reconcile",
                        error_code="stale_running_requires_reconciliation",
                        error_message="任务中断，需核对写入后恢复",
                        updated_at=self._now(),
                    )
                    affected = True
                nodes.append(node)
            if not affected:
                continue
            run = replace(
                run,
                status="paused",
                execution_status="reconcile_required",
                workflow_phase="reconcile",
                recovered_from_checkpoint=True,
                nodes=nodes,
                terminal_reason="stale_running_requires_reconciliation",
                execution_owner="",
                heartbeat_at="",
                lease_expires_at="",
                updated_at=self._now(),
            )
            self.store.save_run(run)
            self.store.append_event(run.run_id, {
                "kind": "run.recovered",
                "summary": "陈旧运行已转入对账",
                "payload": {
                    "previous_status": "running",
                    "execution_status": "reconcile_required",
                },
            })
            recovered += 1
        return {"ok": True, "count": recovered}

    def metrics(self):
        from .metrics import build_metrics

        return build_metrics(
            tool_calls=self.security_store.list("tool_calls"),
            runs=self.store.list_runs(limit=100),
            write_jobs=self.security_store.list("write_jobs"),
            context_runs=self.store.list_context_metrics(limit=100),
            protocol_events=self.security_store.list("protocol_events"),
        )

    def emergency_stop(self):
        self._stopped = True
        (self.store.root / "EMERGENCY_STOP").write_text(
            self._now(),
            encoding="utf-8",
        )
        return {"ok": True, "stopped": True}

    def _observe_run(self, run_id, status, kind="run"):
        try:
            self.observability.append(ObservationEvent(
                event_id=f"{kind}_{run_id}_{uuid.uuid4().hex}",
                run_id=run_id,
                trace_id=run_id,
                span_id=f"{kind}_{run_id}",
                kind=kind,
                status=status,
            ))
        except Exception:
            return

    def _observe_control(self, run_id, action):
        try:
            self.observability.append(ObservationEvent(
                event_id="control_" + uuid.uuid4().hex,
                run_id=run_id,
                trace_id=run_id,
                span_id="control_" + run_id,
                kind="control",
                status="succeeded",
                actor="user",
                payload={"action": action},
            ))
        except Exception:
            return

    def snapshot(self, run_id):
        run = self.store.load_run(run_id)
        counts = {
            "queued": 0,
            "running": 0,
            "suspected_stuck": 0,
            "paused": 0,
            "succeeded": 0,
            "failed": 0,
            "cancelled": 0,
        }
        for node in run.nodes:
            status = node.execution_status
            if status in counts:
                counts[status] += 1
        payload = run.to_dict()
        payload["events"] = self.store.events(run_id)
        payload["health"] = {
            "monitor": "offline" if self._is_stopped() else "online",
            **counts,
        }
        return payload

    def start_async(self, run_id):
        import threading

        if self._is_stopped():
            raise ValueError("supervisor_emergency_stopped")
        if not hasattr(self, "_async_threads"):
            self._async_threads = {}
        existing = self._async_threads.get(run_id)
        if existing and existing.is_alive():
            return existing

        def worker():
            try:
                self.run_to_completion(run_id)
            except Exception as exc:
                self._mark_async_failure(run_id, exc)
            finally:
                self._async_threads.pop(run_id, None)

        thread = threading.Thread(target=worker, daemon=True)
        self._async_threads[run_id] = thread
        thread.start()
        return thread

    def _mark_async_failure(self, run_id, exc):
        try:
            run = self.store.load_run(run_id)
            updated_nodes = []
            for node in run.nodes:
                if node.execution_status in {"queued", "running"}:
                    node = replace(
                        node,
                        status="failed",
                        execution_status="failed",
                        error_code="async_exception",
                        error_message="后台异步执行异常",
                        progress={
                            **node.progress,
                            "current_step": "后台异步执行异常",
                        },
                        updated_at=self._now(),
                    )
                updated_nodes.append(node)
            run = replace(
                run,
                status="failed",
                execution_status="failed",
                nodes=updated_nodes,
                updated_at=self._now(),
                terminal_reason=(
                    "async_exception:" + type(exc).__name__
                ),
            )
            self.store.save_run(run)
            self.store.append_event(run_id, {
                "kind": "run.failed",
                "summary": "后台异步执行异常终止",
                "payload": {
                    "error_type": type(exc).__name__,
                },
            })
        except Exception:
            return


__all__ = ["SupervisorEngine"]
