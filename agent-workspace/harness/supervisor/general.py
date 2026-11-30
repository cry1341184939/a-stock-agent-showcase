from __future__ import annotations

import os
import re
from datetime import datetime
from pathlib import Path


def _safe_name(value):
    value = re.sub(r"[^A-Za-z0-9._-]+", "_", str(value or "document"))
    return value[:100] or "document"


def _normalize_snapshot(value):
    value = value if isinstance(value, dict) else {}
    workspace = value.get("workspace", value)
    databases = value.get("databases", {})
    return (
        workspace if isinstance(workspace, dict) else {},
        databases if isinstance(databases, dict) else {},
    )


class GeneralAgentRuntime:
    """Generates Markdown drafts in an isolated document sandbox."""

    def __init__(self, workspace_reader=None, sandbox_root=None):
        self.workspace_reader = workspace_reader or (lambda: {})
        self.sandbox_root = Path(
            sandbox_root or "document_sandbox"
        ).resolve()

    def _timestamp(self):
        return datetime.now().astimezone().isoformat(timespec="seconds")

    def _render(self, request, run_id, workspace, databases):
        positions = (
            (workspace.get("stocks") or {}).get("positions") or []
        )
        etfs = (workspace.get("etfs") or {}).get("items") or []
        operations = workspace.get("operations") or {}
        delivery = operations.get("deliveryCounts") or {}
        database_summary = databases.get("summary") or {}
        position_lines = [
            "- {name}（{code}）：{shares}股".format(
                name=str(item.get("name") or "名称待确认"),
                code=str(item.get("code") or ""),
                shares=int(item.get("shares") or 0),
            )
            for item in positions
            if isinstance(item, dict)
        ]
        etf_lines = [
            "- {name}（{code}）".format(
                name=str(item.get("name") or "名称待确认"),
                code=str(item.get("code") or ""),
            )
            for item in etfs
            if isinstance(item, dict)
        ]
        lines = [
            "# 通用工作区摘要",
            "",
            "生成时间：{}".format(self._timestamp()),
            "任务：{}".format(request or "生成工作区摘要"),
            "",
            "## 工作台事实",
            "- 交易日：{}".format(workspace.get("tradeDate") or "未知"),
            "- 持仓：",
            *position_lines,
            "- ETF：",
            *etf_lines,
            "- 微信投递：成功{}条，失败{}条".format(
                int(delivery.get("sent") or 0),
                int(delivery.get("failed") or 0),
            ),
            "- 数据库：{}个，异常{}项".format(
                int(database_summary.get("databaseCount") or 0),
                int(database_summary.get("issueCount") or 0),
            ),
            "",
            "## 边界",
            "- 本文档只读生成于独立文档沙箱。",
            "- 未写入生产文档、交易账本、微信或策略。",
            "- Run：{}".format(run_id),
        ]
        return "\n".join(lines) + "\n"

    def run(self, agent_id, contract):
        inputs = dict(contract.get("inputs") or {})
        run_id = str(contract.get("run_id") or "general")
        request = str(
            inputs.get("request")
            or contract.get("objective")
            or "生成工作区摘要"
        )
        now = self._timestamp()
        yield {
            "agent_id": agent_id,
            "stage": "general_document",
            "current_step": "读取只读工作区并生成文档草稿",
            "progress_signature": "general:document",
            "heartbeat_at": now,
            "last_progress_at": now,
        }
        try:
            raw_snapshot = self.workspace_reader()
            workspace, databases = _normalize_snapshot(raw_snapshot)
            body = self._render(
                request,
                run_id,
                workspace,
                databases,
            )
            self.sandbox_root.mkdir(parents=True, exist_ok=True)
            path = self.sandbox_root / (
                _safe_name(run_id) + ".md"
            )
            temp = path.with_suffix(".md.tmp")
            temp.write_text(body, encoding="utf-8")
            os.replace(temp, path)
        except Exception as exc:
            yield {
                "agent_id": agent_id,
                "error": {
                    "code": "general_document_failed",
                    "message": (
                        "General Agent文档生成失败:"
                        + type(exc).__name__
                    ),
                },
                "heartbeat_at": self._timestamp(),
                "last_progress_at": self._timestamp(),
            }
            return
        now = self._timestamp()
        yield {
            "agent_id": agent_id,
            "stage": "completed",
            "current_step": "通用文档草稿完成",
            "progress_signature": "completed",
            "heartbeat_at": now,
            "last_progress_at": now,
            "result": {
                "status": "succeeded",
                "summary": "已生成文档沙箱草稿",
                "artifact_type": "document_result",
                "artifact_content": {
                    "title": "通用工作区摘要",
                    "body": body,
                    "format": "markdown",
                    "sandbox_path": str(path),
                    "citations": [
                        "workspace.snapshot",
                        "database.health",
                    ],
                    "read_only": True,
                },
                "evidence_refs": [
                    "workspace.snapshot",
                    "database.health",
                ],
            },
        }


__all__ = ["GeneralAgentRuntime"]
