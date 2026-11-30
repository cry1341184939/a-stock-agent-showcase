# MCP / A2A 独立协议运行环境

该目录只在独立 Python 虚拟环境中运行，不向 8765 主进程安装依赖。

## 安装

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File tools\setup_protocol_runtime.ps1
```

默认虚拟环境：

`agent-workspace\.protocol-runtime`

也可以设置：

`A_STOCK_PROTOCOL_PYTHON=<python.exe绝对路径>`

## 状态

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File tools\setup_protocol_runtime.ps1 -VerifyOnly
```

## 本机只读 MCP Server

```powershell
& agent-workspace\.protocol-runtime\Scripts\python.exe -X utf8 `
  agent-workspace\protocol_runtime\mcp_server.py `
  --port 8901
```

监听固定为 `127.0.0.1`，提供四个只读工具：

- `astock_workspace_snapshot_read`
- `astock_database_health_read`
- `astock_research_summary_read`
- `astock_market_minute_window_read`

## 本机只读 A2A Agent

```powershell
& agent-workspace\.protocol-runtime\Scripts\python.exe -X utf8 `
  agent-workspace\protocol_runtime\a2a_server.py `
  --port 8902
```

只提供 `astock_readonly_inspect` 技能，JSON-RPC 接口为：

`http://127.0.0.1:8902/a2a/jsonrpc`

## Agent 三层记忆 MCP

默认数据库：

`%APPDATA%\agent-workspace\workspace-data\memory.db`

测试或隔离运行可设置 `A_STOCK_MEMORY_DB`，不得把记忆写入
`data_store.db`、`research/knowledge.db` 或 `governance.db`。

stdio：

```powershell
& agent-workspace\.protocol-runtime\Scripts\python.exe -X utf8 `
  agent-workspace\protocol_runtime\memory_mcp.py `
  --stdio
```

Streamable HTTP：

```powershell
& agent-workspace\.protocol-runtime\Scripts\python.exe -X utf8 `
  agent-workspace\protocol_runtime\memory_mcp.py `
  --port 8903
```

提供 7 个只读工具和 6 个受控写工具：

- `memory_get_context`
- `memory_search`
- `memory_recover_session`
- `memory_get_episode`
- `memory_get_graph_neighborhood`
- `memory_health`
- `memory_get_metrics`
- `memory_write_episode`
- `memory_update_working_state`
- `memory_upsert_structured_candidate`
- `memory_link`
- `memory_promote_candidate`
- `memory_request_forget`

`memory_promote_candidate` 只返回一次性确认预览，不执行激活。
实际激活只能使用本地确定性入口：

```powershell
python -X utf8 tools\memory_cli.py health
python -X utf8 tools\memory_cli.py recover --session-id <会话ID>
python -X utf8 tools\memory_cli.py promote-confirm `
  --action-id <动作ID> --phrase "确认 #<动作ID>"
```

Memory MCP 与只读 MCP/A2A 一样不自动常驻启动。8765 通过
`MemoryAdapter` 调用 JSON Worker；记忆不可用时聊天继续并显式降级。

## 边界

- 不自动启动，不修改 8765/8766/8899。
- 不读取凭据，不接公网；只读 MCP/A2A 不开放业务写工具。
- Memory MCP 只开放记忆域，不开放交易、微信、策略、调度或任意 SQL。
- 外部 Artifact 永远标记 `external_unverified`。
- 协议 SDK 缺失时主进程 fail-closed，不伪造成功。
- Schema 或 Agent Card 漂移时隔离并阻断。
