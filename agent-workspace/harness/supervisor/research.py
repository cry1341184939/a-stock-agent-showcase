from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path

from harness.contracts import stable_hash


class ResearchSandboxStore:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path)
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS research_agent_runs (
                run_id TEXT PRIMARY KEY,
                candidate_hash TEXT NOT NULL,
                summary TEXT NOT NULL,
                snapshot_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS research_batch_runs (
                run_id TEXT PRIMARY KEY,
                batch_id TEXT NOT NULL,
                summary TEXT NOT NULL,
                artifact_hash TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS research_batch_videos (
                run_id TEXT NOT NULL,
                video_id TEXT NOT NULL,
                title TEXT NOT NULL,
                author TEXT NOT NULL,
                published_at TEXT NOT NULL,
                evidence_level TEXT NOT NULL,
                transcript_segment_count INTEGER NOT NULL,
                focus_stock_count INTEGER NOT NULL,
                question_count INTEGER NOT NULL,
                error_count INTEGER NOT NULL,
                content_sha256 TEXT NOT NULL,
                PRIMARY KEY (run_id, video_id)
            )
            """
        )
        connection.commit()
        connection.close()

    def save(self, run_id, summary, candidate):
        payload = json.dumps(
            candidate,
            ensure_ascii=False,
            sort_keys=True,
        )
        connection = sqlite3.connect(self.path)
        connection.execute(
            """
            INSERT OR REPLACE INTO research_agent_runs
            (run_id, candidate_hash, summary, snapshot_json, created_at)
            VALUES (?, ?, ?, ?, datetime('now'))
            """,
            (run_id, stable_hash(candidate), summary, payload),
        )
        connection.commit()
        connection.close()

    def save_batch(self, run_id, batch, report):
        payload = json.dumps(report, ensure_ascii=False, sort_keys=True)
        connection = sqlite3.connect(self.path)
        connection.execute(
            """
            INSERT OR REPLACE INTO research_batch_runs
            (run_id, batch_id, summary, artifact_hash, created_at)
            VALUES (?, ?, ?, ?, datetime('now'))
            """,
            (
                run_id,
                batch.get("batch_id") or "",
                report["summary"],
                stable_hash(report),
            ),
        )
        connection.execute(
            "DELETE FROM research_batch_videos WHERE run_id=?",
            (run_id,),
        )
        for video in batch.get("videos") or []:
            connection.execute(
                """
                INSERT INTO research_batch_videos
                (run_id, video_id, title, author, published_at,
                 evidence_level, transcript_segment_count,
                 focus_stock_count, question_count, error_count,
                 content_sha256)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    str(video.get("video_id") or ""),
                    str(video.get("title") or ""),
                    str(video.get("author") or ""),
                    str(video.get("published_at") or ""),
                    str(video.get("evidence_level") or ""),
                    int(video.get("transcript_segment_count") or 0),
                    len(video.get("focus_stocks") or []),
                    len(video.get("questions") or []),
                    len(video.get("errors") or []),
                    str(video.get("content_sha256") or ""),
                ),
            )
        connection.commit()
        connection.close()
        return payload


def build_research_report(snapshot):
    knowledge = (snapshot or {}).get("knowledge") or {}
    ladder = (snapshot or {}).get("ladder") or {}
    latest_videos = list(knowledge.get("latest_videos") or [])
    branches = list(ladder.get("branches") or [])
    market = ladder.get("market") or {}
    latest_title = (
        str(latest_videos[0].get("title") or "")
        if latest_videos
        else "暂无"
    )
    branch_names = [
        str(item.get("name") or "")
        for item in branches[:5]
        if item.get("name")
    ]
    summary = (
        f"研究库：视频{int(knowledge.get('videos') or 0)}个，"
        f"转写{int(knowledge.get('transcript_segments') or 0)}段，"
        f"预测{int(knowledge.get('predictions') or 0)}条，"
        f"已结算{int(knowledge.get('outcomes') or 0)}条。"
        f"最新梯队{ladder.get('trade_date') or '暂无'}，"
        f"{market.get('phase') or '阶段未知'}，"
        f"最高{int(market.get('max_height') or 0)}板，"
        f"{len(branches)}个分支。"
        f"最新视频：{latest_title}。"
    )
    return {
        "summary": summary,
        "knowledge_counts": {
            "videos": int(knowledge.get("videos") or 0),
            "transcript_segments": int(
                knowledge.get("transcript_segments") or 0
            ),
            "predictions": int(knowledge.get("predictions") or 0),
            "outcomes": int(knowledge.get("outcomes") or 0),
        },
        "ladder": {
            "trade_date": ladder.get("trade_date"),
            "phase": market.get("phase"),
            "max_height": int(market.get("max_height") or 0),
            "branch_names": branch_names,
        },
        "latest_videos": latest_videos,
        "recommended_action": "observe_only",
        "not_a_trade_instruction": True,
    }


class ResearchAgentRuntime:
    def __init__(self, reader, sandbox_path):
        self.reader = reader
        self.sandbox = ResearchSandboxStore(sandbox_path)

    def _timestamp(self):
        return datetime.now().astimezone().isoformat(timespec="seconds")

    def run(self, agent_id, contract):
        now = self._timestamp()
        yield {
            "agent_id": agent_id,
            "stage": "research_snapshot",
            "current_step": "读取研究库和最新梯队",
            "progress_signature": "research:snapshot",
            "heartbeat_at": now,
            "last_progress_at": now,
        }
        try:
            report = build_research_report(self.reader())
            run_id = str(contract.get("run_id") or "run_unknown")
            self.sandbox.save(run_id, report["summary"], report)
        except Exception as exc:
            yield {
                "agent_id": agent_id,
                "error": {
                    "code": "research_analysis_failed",
                    "message": str(exc)[:160],
                },
                "heartbeat_at": self._timestamp(),
                "last_progress_at": self._timestamp(),
            }
            return
        yield {
            "agent_id": agent_id,
            "stage": "completed",
            "current_step": "研究候选生成完成",
            "progress_signature": "completed",
            "heartbeat_at": self._timestamp(),
            "last_progress_at": self._timestamp(),
            "result": {
                "status": "succeeded",
                "summary": report["summary"],
                "artifact_type": "research_candidate",
                "artifact_content": report,
                "evidence_refs": [
                    "research/knowledge.db:read_only",
                    "research/reports:latest_ladder",
                ],
            },
        }


__all__ = [
    "ResearchAgentRuntime",
    "ResearchSandboxStore",
    "build_research_report",
]
