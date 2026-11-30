from __future__ import annotations

from datetime import datetime


def build_operations_report(snapshot):
    workspace = (snapshot or {}).get("workspace") or {}
    stocks = workspace.get("stocks") or {}
    etfs = workspace.get("etfs") or {}
    operations = workspace.get("operations") or {}
    databases = (snapshot or {}).get("databases") or {}
    positions = list(stocks.get("positions") or [])
    candidates = list(stocks.get("candidates") or [])
    events = list(stocks.get("events") or [])
    etf_items = list(etfs.get("items") or [])
    delivery = operations.get("deliveryCounts") or {}
    wechat = operations.get("wechat") or {}
    windows = operations.get("windows") or {}
    db_summary = databases.get("summary") or {}
    warnings = []
    warnings.extend(operations.get("errors") or [])
    warnings.extend(databases.get("warnings") or [])
    wechat_status = str(wechat.get("status") or "unknown")
    wechat_label = (
        "微信已就绪"
        if wechat_status == "ready"
        else "微信状态需关注"
    )
    position_names = "、".join(
        str(item.get("name") or item.get("code") or "")
        for item in positions[:3]
    )
    summary = (
        f"{workspace.get('tradeDate') or '当前'}："
        f"持仓{len(positions)}只"
        f"（{position_names or '无'}），"
        f"候选{len(candidates)}只，事件{len(events)}条，"
        f"ETF{len(etf_items)}只；{wechat_label}，"
        f"已送达{int(delivery.get('delivered') or 0)}条，"
        f"失败{int(delivery.get('failed') or 0)}条。"
        f"数据库{int(db_summary.get('databaseCount') or 0)}个，"
        f"异常{int(db_summary.get('issueCount') or 0)}个。"
    )
    return {
        "summary": summary,
        "trade_date": workspace.get("tradeDate"),
        "counts": {
            "positions": len(positions),
            "candidates": len(candidates),
            "events": len(events),
            "etfs": len(etf_items),
            "delivered": int(delivery.get("delivered") or 0),
            "failed": int(delivery.get("failed") or 0),
            "databases": int(db_summary.get("databaseCount") or 0),
            "database_issues": int(db_summary.get("issueCount") or 0),
        },
        "positions": [
            {
                "code": str(item.get("code") or ""),
                "name": str(item.get("name") or ""),
                "shares": int(item.get("shares") or 0),
            }
            for item in positions
        ],
        "wechat": {
            "status": wechat_status,
            "production_sent": int(wechat.get("productionSent") or 0),
        },
        "warnings": [str(item) for item in warnings if item],
        "windows": {
            "today": {
                "asOf": workspace.get("tradeDate"),
                "events": len(events),
                "delivery": dict(delivery),
            },
            "lifetime": dict(
                operations.get("lifetime")
                or windows.get("lifetime")
                or {}
            ),
            "legacy": dict(
                operations.get("legacy")
                or windows.get("legacy")
                or {}
            ),
        },
    }


class OperationsAgentRuntime:
    def __init__(self, reader):
        self.reader = reader

    def _timestamp(self):
        return datetime.now().astimezone().isoformat(timespec="seconds")

    def run(self, agent_id, contract):
        now = self._timestamp()
        yield {
            "agent_id": agent_id,
            "stage": "operations_snapshot",
            "current_step": "读取持仓、事件、微信和数据库状态",
            "progress_signature": "operations:snapshot",
            "heartbeat_at": now,
            "last_progress_at": now,
        }
        try:
            report = build_operations_report(self.reader())
        except Exception as exc:
            yield {
                "agent_id": agent_id,
                "error": {
                    "code": "operations_snapshot_failed",
                    "message": str(exc)[:160],
                },
                "heartbeat_at": self._timestamp(),
                "last_progress_at": self._timestamp(),
            }
            return
        yield {
            "agent_id": agent_id,
            "stage": "completed",
            "current_step": "只读巡检完成",
            "progress_signature": "completed",
            "heartbeat_at": self._timestamp(),
            "last_progress_at": self._timestamp(),
            "result": {
                "status": "succeeded",
                "summary": report["summary"],
                "artifact_type": "operations_snapshot",
                "artifact_content": report,
                "evidence_refs": ["workspace:read_only"],
            },
        }


__all__ = ["OperationsAgentRuntime", "build_operations_report"]
