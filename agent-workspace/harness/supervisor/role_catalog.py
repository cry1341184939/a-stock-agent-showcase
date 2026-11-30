from __future__ import annotations


TARGET_ROLE_IDS = (
    "main_agent",
    "wechat_channel_agent",
    "general_agent",
    "knowledge_agent",
    "research_agent",
    "leader_strategy_agent",
    "leader_verification_agent",
    "ladder_synthesis_agent",
    "ladder_verification_agent",
    "ladder_publisher_agent",
    "etf_strategy_agent",
    "etf_verification_agent",
    "stock_strategy_agent",
    "stock_verification_agent",
    "panel_agent",
    "operations_agent",
    "repair_agent",
    "repair_verification_agent",
)

ROLE_DISPLAY_NAMES = {
    "main_agent": "主 Agent",
    "wechat_channel_agent": "微信通道 Agent",
    "general_agent": "General Agent",
    "knowledge_agent": "LLM Wiki Agent",
    "research_agent": "抖音证据 Agent",
    "leader_strategy_agent": "龙头策略 Agent",
    "leader_verification_agent": "龙头验收 Agent",
    "ladder_synthesis_agent": "梯队综合 Agent",
    "ladder_verification_agent": "梯队验收 Agent",
    "ladder_publisher_agent": "梯队发布 Agent",
    "etf_strategy_agent": "ETF 策略 Agent",
    "etf_verification_agent": "ETF 验收 Agent",
    "stock_strategy_agent": "个股策略 Agent",
    "stock_verification_agent": "个股验收 Agent",
    "panel_agent": "面板 Agent",
    "operations_agent": "Operations Agent",
    "repair_agent": "Repair Agent",
    "repair_verification_agent": "Repair 验收 Agent",
}


def target_role_ids():
    return TARGET_ROLE_IDS


def require_target_role(role_id):
    value = str(role_id or "").strip()
    if value not in TARGET_ROLE_IDS:
        raise ValueError("unknown_target_role:" + value)
    return value


__all__ = [
    "TARGET_ROLE_IDS",
    "ROLE_DISPLAY_NAMES",
    "target_role_ids",
    "require_target_role",
]
