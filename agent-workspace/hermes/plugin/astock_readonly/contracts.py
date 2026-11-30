from __future__ import annotations


ALLOWED_RESOURCES = {
    "health": "/api/health",
    "workspace": "/api/workspace",
    "stocks": "/api/stocks",
    "etfs": "/api/etfs",
    "operations": "/api/operations",
    "databases": "/api/databases",
    "memory": "/api/memory/status",
    "coding": "/api/coding/status",
    "wechat": "/api/wechat/agent/status",
}

DATE_RESOURCES = frozenset({"stocks", "etfs", "operations"})

TOOL_SPECS = (
    {
        "name": "astock_health",
        "description": "读取 AStock Agent 的本机健康状态。只读。",
        "resource": "health",
    },
    {
        "name": "astock_workspace",
        "description": "读取 AStock 工作台只读摘要。只读。",
        "resource": "workspace",
    },
    {
        "name": "astock_positions",
        "description": "读取当前股票和 ETF 持仓投影。只读。",
        "resource": "stocks",
    },
    {
        "name": "astock_etfs",
        "description": "读取 ETF 行情、信号和运行摘要。只读。",
        "resource": "etfs",
    },
    {
        "name": "astock_operations",
        "description": "读取运行事件、研究梯队和通信状态摘要。只读。",
        "resource": "operations",
    },
    {
        "name": "astock_databases",
        "description": "读取数据库完整性、大小和活动库清单。只读。",
        "resource": "databases",
    },
    {
        "name": "astock_memory_status",
        "description": "读取 Agent 三层记忆健康状态。只读。",
        "resource": "memory",
    },
    {
        "name": "astock_coding_status",
        "description": "读取 Coding 与 Release 控制面状态。只读。",
        "resource": "coding",
    },
    {
        "name": "astock_wechat_status",
        "description": "读取微信连接和发送健康状态。只读。",
        "resource": "wechat",
    },
)

TOOL_NAMES = tuple(item["name"] for item in TOOL_SPECS)

EMPTY_PARAMETERS = {
    "type": "object",
    "properties": {},
    "additionalProperties": False,
}

DATE_PARAMETERS = {
    "type": "object",
    "properties": {
        "trade_date": {
            "type": "string",
            "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}$",
            "description": "可选的交易日，格式 YYYY-MM-DD。",
        },
    },
    "additionalProperties": False,
}
