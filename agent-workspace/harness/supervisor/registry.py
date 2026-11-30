from __future__ import annotations

from dataclasses import replace

from . import models
from .contracts import validate_agent_card
from .governance_scopes import (
    AGENT_GOVERNANCE_SCOPES,
    scope_for_agent,
)
from .security_models import CapabilityGrant


def _grant(capability, scope="*"):
    return CapabilityGrant(capability, scope)


def default_cards():
    return (
        models.AgentCard(
            agent_id="fake_success_agent",
            version="1.0.0",
            name="成功测试 Agent",
            description="生成模拟进度和成功 Artifact",
            task_types=("demo_success",),
            allowed_tools=("fake.progress", "artifact.publish"),
            capabilities=(_grant("workspace.read"),),
            lifecycle_status="sandbox",
            risk_profile="read_only",
        ),
        models.AgentCard(
            agent_id="fake_loop_agent",
            version="1.0.0",
            name="循环测试 Agent",
            description="重复同一进度以触发监工",
            task_types=("demo_loop",),
            allowed_tools=("fake.progress",),
            capabilities=(_grant("workspace.read"),),
            lifecycle_status="sandbox",
            risk_profile="read_only",
            monitor_profile="read_only_recover_once",
        ),
        models.AgentCard(
            agent_id="fake_permission_agent",
            version="1.0.0",
            name="越权测试 Agent",
            description="请求未授权生产写入",
            task_types=("demo_permission",),
            allowed_tools=("fake.progress",),
            capabilities=(_grant("workspace.read"),),
            lifecycle_status="sandbox",
            monitor_profile="high_risk_pause",
            risk_profile="high_risk",
        ),
        models.AgentCard(
            agent_id="operations_agent",
            version="1.1.0",
            name="Operations Agent",
            description="只读汇总运行、持仓、微信和数据库状态",
            lifecycle_status="read_only",
            task_types=(
                "operations_readonly",
                "tool_loop_readonly",
            ),
            capabilities=(
                _grant("workspace.read"),
                _grant("market.read"),
                _grant("portfolio.read"),
                _grant("service.read"),
            ),
            allowed_tools=(
                "workspace.snapshot.read",
                "database.health.read",
            ),
            risk_profile="read_only",
        ),
        models.AgentCard(
            agent_id="research_agent",
            version="1.4.0",
            name="抖音证据 Agent",
            description="下载、转写、OCR、股票映射并正式入库研究证据",
            lifecycle_status="sandbox",
            task_types=(
                "research_snapshot",
                "research_batch",
                "research_live",
                "research_ingest",
            ),
            capabilities=(
                _grant("research.read"),
                _grant("research.inbox.write", "research/inbox/*"),
                _grant("research.sandbox.write", "research_sandbox.db"),
            ),
            allowed_tools=(
                "research.snapshot.read",
                "research.batch.read",
                "research.douyin.extract",
                "research.evidence.ingest",
            ),
            risk_profile="sandbox_write_pause_on_unknown",
        ),
        models.AgentCard(
            agent_id="wechat_channel_agent",
            version="1.1.0",
            name="微信通道 Agent",
            description="处理受控微信队列、确定性成交与投递审计",
            lifecycle_status="production",
            task_types=("wechat_dispatch", "wechat_incident"),
            capabilities=(
                _grant("portfolio.read"),
                _grant("wechat.queue.read"),
                _grant("wechat.queue.write", "wechat_channel"),
                _grant("ledger.write", "portfolio/*"),
                _grant("notification.send", "bound_user"),
            ),
            allowed_tools=(
                "wechat.dispatch.read",
                "wechat.incident.write",
                "trade.deterministic.ingest",
                "wechat.bound.send",
            ),
            risk_profile="high_risk_pause",
        ),
        models.AgentCard(
            agent_id="knowledge_agent",
            version="0.2.0",
            name="LLM Wiki Agent",
            description="读取固定数据快照并写带引用的知识候选",
            lifecycle_status="sandbox",
            task_types=("data_snapshot", "knowledge_candidate"),
            capabilities=(
                _grant("research.read"),
                _grant("knowledge.read"),
                _grant("knowledge.candidate.write", "wiki/*"),
                _grant("document.read", "user_selected/*"),
            ),
            allowed_tools=(
                "data.broker.query",
                "knowledge.read",
                "wiki.candidate.write",
            ),
            risk_profile="sandbox_write_pause_on_unknown",
        ),
        models.AgentCard(
            agent_id="general_agent",
            version="0.1.0",
            name="General Agent",
            description="普通文档任务候选Agent",
            lifecycle_status="sandbox",
            task_types=("general_document",),
            capabilities=(
                _grant("workspace.read"),
                _grant("document.read", "user_selected/*"),
                _grant("document.sandbox.write", "general_sandbox/*"),
            ),
            allowed_tools=(
                "workspace.snapshot.read",
                "document.read",
                "document.sandbox.write",
            ),
            risk_profile="sandbox_write_pause_on_unknown",
        ),
        models.AgentCard(
            agent_id="repair_agent",
            version="1.0.0",
            name="Repair Agent",
            description="只读诊断并生成冻结维修包候选",
            lifecycle_status="sandbox",
            task_types=("repair_diagnose",),
            capabilities=(
                _grant("service.read"),
                _grant("repair.read"),
                _grant("repair.incident.read"),
                _grant("repair.sandbox.write", "repair_runs/*"),
                _grant("repair.plan.write", "repair_runs/*"),
            ),
            allowed_tools=(
                "repair.process.inspect",
                "repair.port.inspect",
                "repair.api.read",
                "repair.log.read",
                "repair.db.read",
                "repair.config.read",
                "repair.scheduler.read",
                "repair.wechat.read",
                "repair.sandbox.run",
            ),
            risk_profile="repair_readonly_sandbox",
        ),
        models.AgentCard(
            agent_id="etf_strategy_agent",
            version="0.1.0",
            name="ETF Strategy Agent",
            description="ETF策略候选Agent",
            lifecycle_status="sandbox",
            task_types=("etf_strategy_candidate",),
            capabilities=(
                _grant("market.read"),
                _grant("research.read"),
                _grant("strategy.candidate.write", "strategy_sandbox/*"),
            ),
            allowed_tools=("market.read", "etf.candidate.write"),
            risk_profile="candidate_write_pause_on_unknown",
        ),
        models.AgentCard(
            agent_id="stock_strategy_agent",
            version="0.1.0",
            name="Stock Strategy Agent",
            description="个股策略候选Agent",
            lifecycle_status="sandbox",
            task_types=("stock_strategy_candidate",),
            capabilities=(
                _grant("market.read"),
                _grant("research.read"),
                _grant("portfolio.read"),
                _grant("strategy.candidate.write", "strategy_sandbox/*"),
            ),
            allowed_tools=(
                "market.read",
                "portfolio.read",
                "stock.candidate.write",
            ),
            risk_profile="candidate_write_pause_on_unknown",
        ),
        models.AgentCard(
            agent_id="main_agent",
            version="0.1.0",
            name="主 Agent",
            description="编排、监工、冲突处理和最终汇总候选角色",
            lifecycle_status="sandbox",
            task_types=("main_summary", "repair_summary"),
            capabilities=(
                _grant("workspace.read"),
                _grant("research.read"),
            ),
            allowed_tools=("workspace.snapshot.read",),
            risk_profile="read_only",
        ),
        models.AgentCard(
            agent_id="leader_strategy_agent",
            version="0.1.0",
            name="龙头策略 Agent",
            description="情绪周期、梯队和次日预测候选 Agent",
            lifecycle_status="sandbox",
            task_types=("leader_strategy_candidate",),
            capabilities=(
                _grant("research.read"),
                _grant(
                    "strategy.candidate.write",
                    "leader_sandbox/*",
                ),
            ),
            allowed_tools=(
                "research.snapshot.read",
                "leader.candidate.write",
            ),
            risk_profile="candidate_write_pause_on_unknown",
        ),
        models.AgentCard(
            agent_id="leader_verification_agent",
            version="0.1.0",
            name="龙头验收 Agent",
            description="独立检查证据、反例、前视和候选边界",
            lifecycle_status="sandbox",
            task_types=("leader_verification",),
            capabilities=(
                _grant("research.read"),
                _grant(
                    "strategy.candidate.write",
                    "leader_sandbox/*",
                ),
            ),
            allowed_tools=(
                "leader.candidate.read",
                "leader.verify",
            ),
            risk_profile="read_only",
        ),
        models.AgentCard(
            agent_id="ladder_synthesis_agent",
            version="1.0.0",
            name="梯队综合 Agent",
            description="聚合当日证据并自主生成动态连板梯队候选",
            lifecycle_status="sandbox",
            task_types=(
                "leader_ladder_context",
                "leader_ladder_synthesis",
            ),
            capabilities=(
                _grant("research.read"),
            ),
            allowed_tools=(
                "leader.ladder.context.read",
                "leader.ladder.synthesize",
            ),
            risk_profile="read_only",
        ),
        models.AgentCard(
            agent_id="ladder_verification_agent",
            version="1.0.0",
            name="梯队验收 Agent",
            description="独立检查梯队候选、证据和交易语言边界",
            lifecycle_status="sandbox",
            task_types=("leader_ladder_verification",),
            capabilities=(
                _grant("research.read"),
            ),
            allowed_tools=("leader.ladder.verify",),
            risk_profile="read_only",
        ),
        models.AgentCard(
            agent_id="ladder_publisher_agent",
            version="1.0.0",
            name="梯队发布 Agent",
            description="原子发布梯队快照并写入研究发布事件",
            lifecycle_status="sandbox",
            task_types=("leader_ladder_publish",),
            capabilities=(
                _grant("research.read"),
                _grant(
                    "research.report.write",
                    "research/reports/*",
                ),
            ),
            allowed_tools=("research.report.publish",),
            risk_profile="sandbox_write_pause_on_unknown",
        ),
        models.AgentCard(
            agent_id="etf_verification_agent",
            version="0.1.0",
            name="ETF 验收 Agent",
            description="ETF 样本外、回放、反例和变更前验收角色",
            lifecycle_status="sandbox",
            task_types=("etf_strategy_verification",),
            capabilities=(
                _grant("market.read"),
                _grant("research.read"),
                _grant(
                    "strategy.candidate.write",
                    "strategy_sandbox/*",
                ),
            ),
            allowed_tools=("etf.verify",),
            risk_profile="read_only",
        ),
        models.AgentCard(
            agent_id="stock_verification_agent",
            version="0.1.0",
            name="个股验收 Agent",
            description="个股策略样本外、反例和变更前验收角色",
            lifecycle_status="sandbox",
            task_types=("stock_strategy_verification",),
            capabilities=(
                _grant("market.read"),
                _grant("portfolio.read"),
                _grant("research.read"),
                _grant(
                    "strategy.candidate.write",
                    "strategy_sandbox/*",
                ),
            ),
            allowed_tools=(
                "stock.verify",
            ),
            risk_profile="read_only",
        ),
        models.AgentCard(
            agent_id="panel_agent",
            version="0.1.0",
            name="面板 Agent",
            description="只渲染经过验收的层级、版本和新鲜度数据",
            lifecycle_status="sandbox",
            task_types=("panel_update_candidate",),
            capabilities=(
                _grant("workspace.read"),
                _grant(
                    "document.sandbox.write",
                    "panel_sandbox/*",
                ),
            ),
            allowed_tools=(
                "workspace.snapshot.read",
                "panel.candidate.write",
            ),
            risk_profile="sandbox_write_pause_on_unknown",
        ),
        models.AgentCard(
            agent_id="repair_verification_agent",
            version="1.0.0",
            name="Repair 验收 Agent",
            description="独立复现、测试、验证和维修后复验",
            lifecycle_status="sandbox",
            task_types=("repair_verification",),
            capabilities=(
                _grant("service.read"),
                _grant("repair.read"),
                _grant("repair.incident.read"),
                _grant("repair.incident.write"),
                _grant("repair.verification.write", "repair_runs/*"),
            ),
            allowed_tools=(
                "repair.process.inspect",
                "repair.port.inspect",
                "repair.api.read",
                "repair.log.read",
                "repair.db.read",
                "repair.config.read",
                "repair.scheduler.read",
                "repair.wechat.read",
                "repair.sandbox.run",
            ),
            risk_profile="repair_readonly_sandbox",
        ),
        models.AgentCard(
            agent_id="coding_architect",
            version="1.0.0",
            name="Coding Architect",
            description="只读扫描仓库、发现测试入口并生成改变计划",
            lifecycle_status="read_only",
            task_types=("coding_architecture",),
            capabilities=(
                _grant("coding.repo.read", "coding_lab/repos/*"),
                _grant("coding.test.read", "coding_lab/repos/*"),
            ),
            allowed_tools=(
                "coding.repo.scan",
                "coding.test.discover",
            ),
            risk_profile="read_only",
        ),
        models.AgentCard(
            agent_id="coding_coder",
            version="1.0.0",
            name="Coding Coder",
            description="唯一代码写入者，只修改隔离 worktree",
            lifecycle_status="sandbox",
            task_types=("coding_patch",),
            capabilities=(
                _grant("coding.repo.read", "coding_lab/worktrees/*"),
                _grant(
                    "coding.worktree.manage",
                    "coding_lab/worktrees/*",
                ),
                _grant(
                    "coding.patch.write",
                    "coding_lab/worktrees/*",
                ),
                _grant("coding.test.execute", "coding_lab/*"),
                _grant("coding.artifact.write", "coding_lab/*"),
            ),
            allowed_tools=(
                "coding.worktree.prepare",
                "coding.patch.apply",
                "coding.test.run",
                "coding.bundle.collect",
            ),
            risk_profile="sandbox_write_pause_on_unknown",
        ),
        models.AgentCard(
            agent_id="coding_reviewer",
            version="1.0.0",
            name="Coding Reviewer",
            description="只读复核 Diff 和测试，不修改候选代码",
            lifecycle_status="sandbox",
            task_types=("coding_review",),
            capabilities=(
                _grant("coding.repo.read", "coding_lab/reviews/*"),
                _grant("coding.test.read", "coding_lab/reviews/*"),
                _grant("coding.test.execute", "coding_lab/reviews/*"),
                _grant("coding.artifact.write", "coding_lab/*"),
            ),
            allowed_tools=(
                "coding.review.read",
                "coding.test.run",
                "coding.review.publish",
            ),
            risk_profile="coding_reviewer_readonly_sandbox",
        ),
        models.AgentCard(
            agent_id="gui_computer_agent",
            version="1.0.0",
            name="GUI Computer Agent",
            description="在隔离测试桌面执行观察-动作-复验",
            lifecycle_status="sandbox",
            task_types=("gui_verify",),
            capabilities=(
                _grant("gui.observe", "gui_lab/*"),
                _grant("gui.action", "gui_lab/*"),
                _grant("coding.artifact.write", "coding_lab/*"),
            ),
            allowed_tools=(
                "gui.window.observe",
                "gui.action.perform",
                "gui.replay.record",
            ),
            risk_profile="gui_sandbox_pause_on_unknown",
        ),
    )


class AgentRegistry:
    def __init__(self, cards=()):
        self._cards = {}
        for card in cards:
            self.register(card)

    def register(self, card):
        if card.agent_id in AGENT_GOVERNANCE_SCOPES:
            expected_scope = scope_for_agent(card.agent_id)
            if (
                card.governance_scope
                and card.governance_scope != expected_scope
            ):
                raise ValueError("governance_scope_mismatch")
            card = replace(
                card,
                governance_scope=expected_scope,
            )
        validate_agent_card(card)
        self._cards[card.agent_id] = card
        return card

    def get(self, agent_id):
        if agent_id not in self._cards:
            raise KeyError(agent_id)
        return self._cards[agent_id]

    def get_for_task(self, agent_id, task_type):
        card = self.get(agent_id)
        if task_type and task_type not in card.task_types:
            raise ValueError("task_type_not_supported")
        return card

    def names(self):
        return sorted(self._cards)

    def list_public(self):
        return [self._cards[name].to_dict() for name in self.names()]

    @classmethod
    def default(cls):
        return cls(default_cards())


__all__ = ["AgentRegistry", "default_cards"]
