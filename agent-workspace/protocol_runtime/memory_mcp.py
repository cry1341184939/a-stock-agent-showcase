from __future__ import annotations

import argparse
import asyncio
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import Field

try:
    from harness.memory.adapter import default_memory_db
    from harness.memory.service import MemoryService
except ModuleNotFoundError:
    import sys

    sys.path.insert(
        0,
        str(Path(__file__).resolve().parents[1]),
    )
    from harness.memory.adapter import default_memory_db
    from harness.memory.service import MemoryService


READ_ONLY = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)
WRITE_IDEMPOTENT = ToolAnnotations(
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)
WRITE_NON_IDEMPOTENT = ToolAnnotations(
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=False,
    openWorldHint=False,
)


def _db_path(value=None):
    return Path(value or default_memory_db()).expanduser().resolve()


def build_server(db_path=None):
    service = MemoryService(_db_path(db_path))
    server = MCPServer(
        name="agent_memory_mcp",
        title="Agent 三层记忆服务",
        description=(
            "提供工作记忆、只追加情景记忆、候选结构化事实、"
            "SQLite GraphRAG 检索、跨会话恢复和记忆健康指标。"
        ),
        version="1.0.0",
    )

    @server.tool(
        name="memory_get_context",
        title="读取记忆上下文",
        description=(
            "读取当前工作状态、相关情景、已激活事实和候选事实，"
            "返回来源引用、时间、信任级和预算信息。"
        ),
        annotations=READ_ONLY,
        structured_output=True,
    )
    def memory_get_context(
        scope: str = Field(
            description="记忆作用域，例如 main",
        ),
        session_id: str = Field(
            default="",
            description="当前会话ID",
        ),
        conversation_id: str = Field(
            default="",
            description="稳定对话ID",
        ),
        query: str = Field(
            default="",
            description="当前问题或检索主题",
        ),
        episode_limit: int = Field(
            default=8,
            ge=1,
            le=30,
            description="最多返回情景数",
        ),
        max_chars: int = Field(
            default=12000,
            ge=1000,
            le=30000,
            description="记忆上下文最大字符数",
        ),
        entity_id: str = Field(
            default="",
            description="可选图扩展起点实体ID",
        ),
        entity_name: str = Field(
            default="",
            description="可选图扩展起点实体名称",
        ),
    ) -> dict[str, Any]:
        return service.dispatch(
            "memory_get_context",
            {
                "scope": scope,
                "session_id": session_id,
                "conversation_id": conversation_id,
                "query": query,
                "episode_limit": episode_limit,
                "max_chars": max_chars,
                "entity_id": entity_id,
                "entity_name": entity_name,
            },
        )

    @server.tool(
        name="memory_search",
        title="搜索记忆",
        description=(
            "按作用域、时间、信任级和关键词检索情景与结构化事实。"
            "结果必须保留来源引用和时间。"
        ),
        annotations=READ_ONLY,
        structured_output=True,
    )
    def memory_search(
        scope: str = Field(description="记忆作用域"),
        query: str = Field(description="检索关键词"),
        scopes: list[str] = Field(
            default_factory=list,
            description="可选显式多作用域白名单",
        ),
        limit: int = Field(
            default=10,
            ge=1,
            le=50,
            description="最多返回条数",
        ),
        trust_levels: list[str] = Field(
            default_factory=list,
            description="可选信任级过滤",
        ),
        since: str = Field(
            default="",
            description="最早事件时间，ISO-8601",
        ),
        until: str = Field(
            default="",
            description="最晚事件时间，ISO-8601",
        ),
    ) -> dict[str, Any]:
        return service.dispatch(
            "memory_search",
            {
                "scope": scope,
                "scopes": scopes,
                "query": query,
                "limit": limit,
                "trust_levels": trust_levels,
                "since": since,
                "until": until,
            },
        )

    @server.tool(
        name="memory_recover_session",
        title="恢复会话",
        description=(
            "按会话ID或对话ID恢复工作状态、检查点、最近情景和"
            "待确认动作。"
        ),
        annotations=READ_ONLY,
        structured_output=True,
    )
    def memory_recover_session(
        scope: str = Field(description="记忆作用域"),
        session_id: str = Field(
            default="",
            description="会话ID",
        ),
        conversation_id: str = Field(
            default="",
            description="稳定对话ID",
        ),
        limit: int = Field(
            default=10,
            ge=1,
            le=50,
            description="最近情景条数",
        ),
    ) -> dict[str, Any]:
        return service.dispatch(
            "memory_recover_session",
            {
                "scope": scope,
                "session_id": session_id,
                "conversation_id": conversation_id,
                "limit": limit,
            },
        )

    @server.tool(
        name="memory_get_episode",
        title="读取情景",
        description="按ID读取一条情景记录及其来源和脱敏状态。",
        annotations=READ_ONLY,
        structured_output=True,
    )
    def memory_get_episode(
        scope: str = Field(description="记忆作用域"),
        episode_id: str = Field(description="情景ID"),
    ) -> dict[str, Any]:
        return service.dispatch(
            "memory_get_episode",
            {
                "scope": scope,
                "episode_id": episode_id,
            },
        )

    @server.tool(
        name="memory_get_graph_neighborhood",
        title="读取图邻域",
        description=(
            "从实体出发做最多两跳关系扩展，返回受限节点、边、"
            "候选/激活状态和来源。"
        ),
        annotations=READ_ONLY,
        structured_output=True,
    )
    def memory_get_graph_neighborhood(
        scope: str = Field(description="记忆作用域"),
        entity_id: str = Field(
            default="",
            description="实体ID",
        ),
        entity_name: str = Field(
            default="",
            description="实体名称",
        ),
        max_hops: int = Field(
            default=2,
            ge=1,
            le=2,
            description="最大扩展跳数",
        ),
        max_nodes: int = Field(
            default=20,
            ge=1,
            le=100,
            description="最大节点数",
        ),
        max_edges: int = Field(
            default=30,
            ge=0,
            le=200,
            description="最大边数",
        ),
    ) -> dict[str, Any]:
        return service.dispatch(
            "memory_get_graph_neighborhood",
            {
                "scope": scope,
                "entity_id": entity_id,
                "entity_name": entity_name,
                "max_hops": max_hops,
                "max_nodes": max_nodes,
                "max_edges": max_edges,
            },
        )

    @server.tool(
        name="memory_health",
        title="读取记忆健康",
        description=(
            "只读检查独立记忆库的 Schema、完整性、FTS5 和计数。"
        ),
        annotations=READ_ONLY,
        structured_output=True,
    )
    def memory_health() -> dict[str, Any]:
        return service.dispatch("memory_health", {})

    @server.tool(
        name="memory_get_metrics",
        title="读取记忆指标",
        description=(
            "读取恢复、检查点、去重和延迟指标；无样本比率返回 null。"
        ),
        annotations=READ_ONLY,
        structured_output=True,
    )
    def memory_get_metrics() -> dict[str, Any]:
        return service.dispatch("memory_get_metrics", {})

    @server.tool(
        name="memory_write_episode",
        title="写入情景记忆",
        description=(
            "只追加写入一条已脱敏情景。幂等键重复时返回原记录，"
            "不覆盖历史。"
        ),
        annotations=WRITE_IDEMPOTENT,
        structured_output=True,
    )
    def memory_write_episode(
        scope: str = Field(description="记忆作用域"),
        session_id: str = Field(description="会话ID"),
        kind: str = Field(description="情景类型"),
        content: str = Field(description="情景正文"),
        idempotency_key: str = Field(description="幂等键"),
        conversation_id: str = Field(
            default="",
            description="稳定对话ID",
        ),
        task_id: str = Field(
            default="",
            description="任务ID",
        ),
        run_id: str = Field(
            default="",
            description="运行ID",
        ),
        role: str = Field(
            default="",
            description="消息角色",
        ),
        summary: str = Field(
            default="",
            description="情景摘要",
        ),
        event_at: str = Field(
            default="",
            description="业务事件时间",
        ),
        observed_at: str = Field(
            default="",
            description="观察时间",
        ),
        trust_level: str = Field(
            default="system_derived",
            description="信任级",
        ),
        source_refs: list[str] = Field(
            default_factory=list,
            description="来源引用",
        ),
    ) -> dict[str, Any]:
        return service.dispatch(
            "memory_write_episode",
            {
                "scope": scope,
                "session_id": session_id,
                "kind": kind,
                "content": content,
                "idempotency_key": idempotency_key,
                "conversation_id": conversation_id,
                "task_id": task_id,
                "run_id": run_id,
                "role": role,
                "summary": summary,
                "event_at": event_at,
                "observed_at": observed_at,
                "trust_level": trust_level,
                "source_refs": source_refs,
            },
        )

    @server.tool(
        name="memory_update_working_state",
        title="更新工作记忆",
        description=(
            "写入当前任务、检查点和待确认动作。重复调用会增加版本；"
            "expected_version 不匹配时拒绝覆盖。"
        ),
        annotations=WRITE_NON_IDEMPOTENT,
        structured_output=True,
    )
    def memory_update_working_state(
        scope: str = Field(description="记忆作用域"),
        session_id: str = Field(description="会话ID"),
        status: str = Field(description="当前工作状态"),
        task_id: str = Field(
            default="",
            description="任务ID",
        ),
        conversation_id: str = Field(
            default="",
            description="稳定对话ID",
        ),
        run_id: str = Field(
            default="",
            description="运行ID",
        ),
        checkpoint: dict[str, Any] = Field(
            default_factory=dict,
            description="恢复检查点",
        ),
        pending_action: dict[str, Any] = Field(
            default_factory=dict,
            description="待确认动作摘要",
        ),
        expected_version: int | None = Field(
            default=None,
            ge=0,
            description="可选乐观并发版本",
        ),
    ) -> dict[str, Any]:
        return service.dispatch(
            "memory_update_working_state",
            {
                "scope": scope,
                "session_id": session_id,
                "status": status,
                "task_id": task_id,
                "conversation_id": conversation_id,
                "run_id": run_id,
                "checkpoint": checkpoint,
                "pending_action": pending_action,
                "expected_version": expected_version,
            },
        )

    @server.tool(
        name="memory_upsert_structured_candidate",
        title="写入候选事实",
        description=(
            "只写候选结构化事实，必须提供来源。该工具不能激活事实。"
        ),
        annotations=WRITE_IDEMPOTENT,
        structured_output=True,
    )
    def memory_upsert_structured_candidate(
        scope: str = Field(description="记忆作用域"),
        subject_name: str = Field(description="主语实体名称"),
        predicate: str = Field(description="谓词"),
        object_value: str = Field(description="宾语值"),
        source_refs: list[str] = Field(
            description="事实来源，至少一项",
        ),
        subject_type: str = Field(
            default="topic",
            description="主语实体类型",
        ),
        object_type: str = Field(
            default="",
            description="可选宾语实体类型",
        ),
        object_entity_name: str = Field(
            default="",
            description="可选宾语实体名称",
        ),
        confidence: float = Field(
            default=0.5,
            ge=0.0,
            le=1.0,
            description="候选置信度",
        ),
        trust_level: str = Field(
            default="model_generated",
            description="候选信任级",
        ),
        source_episode_id: str = Field(
            default="",
            description="来源情景ID",
        ),
        valid_from: str = Field(
            default="",
            description="有效开始时间",
        ),
        valid_until: str = Field(
            default="",
            description="有效结束时间",
        ),
    ) -> dict[str, Any]:
        return service.dispatch(
            "memory_upsert_structured_candidate",
            {
                "scope": scope,
                "subject_name": subject_name,
                "predicate": predicate,
                "object_value": object_value,
                "source_refs": source_refs,
                "subject_type": subject_type,
                "object_type": object_type,
                "object_entity_name": object_entity_name,
                "confidence": confidence,
                "trust_level": trust_level,
                "source_episode_id": source_episode_id,
                "valid_from": valid_from,
                "valid_until": valid_until,
            },
        )

    @server.tool(
        name="memory_link",
        title="写入候选关系",
        description=(
            "在已存在实体之间写入候选关系，必须提供来源。"
            "该工具不能激活关系。"
        ),
        annotations=WRITE_IDEMPOTENT,
        structured_output=True,
    )
    def memory_link(
        scope: str = Field(description="记忆作用域"),
        from_entity_id: str = Field(description="起点实体ID"),
        relation_type: str = Field(description="关系类型"),
        to_entity_id: str = Field(description="终点实体ID"),
        source_refs: list[str] = Field(
            description="关系来源，至少一项",
        ),
        confidence: float = Field(
            default=0.5,
            ge=0.0,
            le=1.0,
            description="候选关系置信度",
        ),
        trust_level: str = Field(
            default="model_generated",
            description="候选信任级",
        ),
    ) -> dict[str, Any]:
        return service.dispatch(
            "memory_link",
            {
                "scope": scope,
                "from_entity_id": from_entity_id,
                "relation_type": relation_type,
                "to_entity_id": to_entity_id,
                "source_refs": source_refs,
                "confidence": confidence,
                "trust_level": trust_level,
            },
        )

    @server.tool(
        name="memory_promote_candidate",
        title="申请候选激活预览",
        description=(
            "只为候选事实生成一次性确认预览和精确短语，"
            "绝不直接激活。实际确认必须走本地确定性入口。"
        ),
        annotations=WRITE_NON_IDEMPOTENT,
        structured_output=True,
    )
    def memory_promote_candidate(
        scope: str = Field(description="记忆作用域"),
        fact_id: str = Field(description="候选事实ID"),
    ) -> dict[str, Any]:
        return service.dispatch(
            "memory_promote_candidate",
            {
                "scope": scope,
                "fact_id": fact_id,
            },
        )

    @server.tool(
        name="memory_request_forget",
        title="申请遗忘",
        description=(
            "登记遗忘请求并抑制后续检索，不物理删除审计历史。"
        ),
        annotations=WRITE_IDEMPOTENT,
        structured_output=True,
    )
    def memory_request_forget(
        scope: str = Field(description="记忆作用域"),
        target_type: str = Field(description="episode/fact/relation"),
        target_id: str = Field(description="目标ID"),
        reason: str = Field(description="遗忘原因"),
        source_refs: list[str] = Field(
            default_factory=list,
            description="请求来源",
        ),
    ) -> dict[str, Any]:
        return service.dispatch(
            "memory_request_forget",
            {
                "scope": scope,
                "target_type": target_type,
                "target_id": target_id,
                "reason": reason,
                "source_refs": source_refs,
            },
        )

    return server


def build_app(port, db_path=None):
    server = build_server(db_path=db_path)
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
        description="Agent 三层记忆 MCP Server"
    )
    parser.add_argument("--db", default="")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8903)
    parser.add_argument("--stdio", action="store_true")
    args = parser.parse_args(argv)
    if args.host not in {"127.0.0.1", "localhost"}:
        raise SystemExit("Memory MCP只允许绑定回环地址")
    server = build_server(db_path=args.db or None)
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
