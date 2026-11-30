from __future__ import annotations

import argparse
import asyncio
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

try:
    from protocol_runtime.sources import ReadOnlySources
except ModuleNotFoundError:
    import sys

    sys.path.insert(
        0,
        str(Path(__file__).resolve().parents[1]),
    )
    from protocol_runtime.sources import ReadOnlySources


class DatabaseHealthItem(BaseModel):
    exists: bool
    bytes: int | None = None
    integrity: str
    quick_check: str


class DatabaseHealthOutput(BaseModel):
    data_store: DatabaseHealthItem | None = None
    governance: DatabaseHealthItem | None = None
    research: DatabaseHealthItem | None = None
    message_agent: DatabaseHealthItem | None = None
    wechat_channel: DatabaseHealthItem | None = None
    repair_agent: DatabaseHealthItem | None = None
    agent_upgrade_plan: DatabaseHealthItem | None = None


class WorkspaceOutput(BaseModel):
    snapshot: dict[str, Any]


class ResearchSummaryOutput(BaseModel):
    counts: dict[str, int]
    latest_video_date: str | None
    observed_at: str


class MinuteWindowOutput(BaseModel):
    date: str
    code: str
    rows: list[dict[str, Any]]
    row_count: int
    observed_at: str


READ_ONLY = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)


def _project_root():
    return Path(__file__).resolve().parents[2]


def build_server(sources=None):
    sources = sources or ReadOnlySources(_project_root())
    server = MCPServer(
        name="astock_readonly_mcp",
        title="A股只读数据服务",
        description="只读工作台、数据库健康、研究摘要和分钟窗口。",
        version="1.0.0",
    )

    @server.tool(
        name="astock_database_health_read",
        title="读取数据库健康",
        description="只读检查项目七个SQLite数据库的完整性和快速检查。",
        annotations=READ_ONLY,
        structured_output=True,
    )
    def astock_database_health_read() -> DatabaseHealthOutput:
        return DatabaseHealthOutput(**sources.database_health())

    @server.tool(
        name="astock_workspace_snapshot_read",
        title="读取工作台摘要",
        description="通过本机只读接口读取Agent工作台摘要。",
        annotations=READ_ONLY,
        structured_output=True,
    )
    def astock_workspace_snapshot_read() -> WorkspaceOutput:
        return WorkspaceOutput(
            snapshot=sources.workspace_snapshot()
        )

    @server.tool(
        name="astock_research_summary_read",
        title="读取研究库摘要",
        description="只读统计研究视频、转写、预测和结算数量。",
        annotations=READ_ONLY,
        structured_output=True,
    )
    def astock_research_summary_read() -> ResearchSummaryOutput:
        return ResearchSummaryOutput(**sources.research_summary())

    @server.tool(
        name="astock_market_minute_window_read",
        title="读取分钟窗口",
        description="按日期和六位股票代码读取最多200条分钟数据。",
        annotations=READ_ONLY,
        structured_output=True,
    )
    def astock_market_minute_window_read(
        code: str = Field(
            description="六位股票或ETF代码",
            pattern=r"^\d{6}$",
        ),
        date: str = Field(
            default="",
            description="交易日，YYYY-MM-DD；留空使用今天",
        ),
        limit: int = Field(
            default=50,
            ge=1,
            le=200,
            description="最多返回条数",
        ),
    ) -> MinuteWindowOutput:
        return MinuteWindowOutput(
            **sources.minute_window(code, date, limit)
        )

    return server


def build_app(port, sources=None):
    server = build_server(sources)
    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=[
            f"127.0.0.1:{port}",
            f"localhost:{port}",
        ],
        allowed_origins=[
            f"http://127.0.0.1:{port}",
            f"http://localhost:{port}",
        ],
    )
    return server.streamable_http_app(
        host="127.0.0.1",
        transport_security=security,
    )


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="A股只读MCP Server"
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8901)
    parser.add_argument("--stdio", action="store_true")
    args = parser.parse_args(argv)
    if args.host not in {"127.0.0.1", "localhost"}:
        raise SystemExit("MCP Server只允许绑定回环地址")
    server = build_server()
    if args.stdio:
        asyncio.run(server.run_stdio_async())
        return
    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=[
            f"127.0.0.1:{args.port}",
            f"localhost:{args.port}",
        ],
        allowed_origins=[
            f"http://127.0.0.1:{args.port}",
            f"http://localhost:{args.port}",
        ],
    )
    asyncio.run(
        server.run_streamable_http_async(
            host="127.0.0.1",
            port=args.port,
            transport_security=security,
            stateless_http=True,
            json_response=True,
        )
    )


if __name__ == "__main__":
    main()
