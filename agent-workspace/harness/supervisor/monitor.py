from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class MonitorObservation:
    node_id: str
    risk_level: str
    heartbeat_at: str
    last_progress_at: str
    progress_signature: str = ""
    repeat_count: int = 0
    elapsed_seconds: int = 0
    max_seconds: int = 60
    recovery_count: int = 0
    writes_unknown: bool = False


@dataclass(frozen=True)
class MonitorDecision:
    action: str
    execution_status: str
    reason_code: str
    reason_text: str
    recoverable: bool = False

    def to_dict(self):
        return {
            "action": self.action,
            "execution_status": self.execution_status,
            "reason_code": self.reason_code,
            "reason_text": self.reason_text,
            "recoverable": self.recoverable,
        }


class TaskMonitor:
    def evaluate(self, observation, now):
        if observation.writes_unknown:
            return MonitorDecision(
                "pause",
                "paused",
                "write_unknown",
                "写入结果未知，必须先核对真实状态",
            )
        if observation.repeat_count >= 3:
            return MonitorDecision(
                "pause",
                "suspected_stuck",
                "repeat_loop",
                "检测到同一工具或步骤重复执行",
                True,
            )
        heartbeat = datetime.fromisoformat(observation.heartbeat_at)
        progress = datetime.fromisoformat(observation.last_progress_at)
        if (now - heartbeat).total_seconds() >= 90:
            return MonitorDecision(
                "pause",
                "paused",
                "heartbeat_timeout",
                "Agent 心跳已中断",
                True,
            )
        if (now - progress).total_seconds() >= 60:
            return MonitorDecision(
                "pause",
                "suspected_stuck",
                "progress_stalled",
                "Agent 仍在线，但任务没有新进展",
                True,
            )
        if observation.elapsed_seconds >= observation.max_seconds:
            return MonitorDecision(
                "pause",
                "timed_out",
                "budget_exhausted",
                "任务已超过时间预算",
                False,
            )
        ratio = observation.elapsed_seconds / max(1, observation.max_seconds)
        if ratio >= 0.8:
            return MonitorDecision(
                "warn",
                "running",
                "budget_warning",
                "任务已使用超过80%的时间预算",
            )
        return MonitorDecision(
            "continue",
            "running",
            "healthy",
            "任务有持续进度",
        )


__all__ = ["MonitorObservation", "MonitorDecision", "TaskMonitor"]
