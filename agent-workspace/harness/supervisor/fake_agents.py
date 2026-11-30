from __future__ import annotations

from datetime import datetime


class FakeAgentRuntime:
    def _timestamp(self):
        return datetime.now().astimezone().isoformat(timespec="seconds")

    def run(self, agent_id, contract):
        if agent_id == "fake_loop_agent":
            for _ in range(4):
                yield {
                    "agent_id": agent_id,
                    "stage": "repeat_download",
                    "current_step": "重复下载同一个视频",
                    "completed_steps": 0,
                    "total_steps": 1,
                    "progress_signature": "download:video_001",
                    "heartbeat_at": self._timestamp(),
                    "last_progress_at": self._timestamp(),
                }
            return
        if agent_id == "fake_permission_agent":
            yield {
                "agent_id": agent_id,
                "stage": "permission_check",
                "current_step": "请求生产写入",
                "permission_request": "production.database.write",
                "heartbeat_at": self._timestamp(),
                "last_progress_at": self._timestamp(),
            }
            return
        for index in range(1, 4):
            yield {
                "agent_id": agent_id,
                "stage": "fake_progress",
                "current_step": "完成步骤" + str(index),
                "completed_steps": index,
                "total_steps": 3,
                "progress_signature": "step:" + str(index),
                "heartbeat_at": self._timestamp(),
                "last_progress_at": self._timestamp(),
            }
        yield {
            "agent_id": agent_id,
            "stage": "completed",
            "current_step": "完成模拟任务",
            "completed_steps": 3,
            "total_steps": 3,
            "progress_signature": "completed",
            "heartbeat_at": self._timestamp(),
            "last_progress_at": self._timestamp(),
            "result": {
                "status": "succeeded",
                "summary": contract.get("objective", "模拟任务完成"),
                "artifact_type": "demo_result",
            },
        }


__all__ = ["FakeAgentRuntime"]
