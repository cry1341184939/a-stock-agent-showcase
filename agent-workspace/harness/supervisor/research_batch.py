from __future__ import annotations

import inspect
import json
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

from .research import ResearchSandboxStore


BATCH_ID_RE = re.compile(r"^batch_[A-Za-z0-9_-]{1,96}$")


class DouyinExtractionAdapter:
    def __init__(self, project_root):
        self.project_root = Path(project_root).resolve()

    def _validate_url(self, url):
        normalized = str(url or "").strip()
        host = urlparse(normalized).netloc.lower()
        if not normalized or not (
            host.endswith("douyin.com")
            or host.endswith("iesdouyin.com")
        ):
            raise ValueError("douyin_url_required")
        return normalized

    def plan(self, urls, output_dir, ocr=False):
        validated = [self._validate_url(url) for url in urls]
        if not validated:
            raise ValueError("at_least_one_url_required")
        output_path = Path(output_dir)
        if not output_path.is_absolute():
            output_path = self.project_root / output_path
        output_path = output_path.resolve()
        allowed_root = (
            self.project_root / "research" / "inbox"
        ).resolve()
        if (
            output_path != allowed_root
            and allowed_root not in output_path.parents
        ):
            raise ValueError("output_must_be_under_research_inbox")
        command = [
            sys.executable,
            "-X",
            "utf8",
            str(self.project_root / "tools" / "research_cli.py"),
            "extract-batch",
        ]
        for url in validated:
            command.extend(["--url", url])
        command.extend([
            "--output-dir",
            str(output_path),
            "--whisper-model",
            "small",
            "--transcribe-beam-size",
            "1",
        ])
        if ocr:
            command.extend(["--ocr", "--max-frames", "8"])
        return {
            "command": command,
            "output_dir": str(output_path),
            "network_access": False,
        }


def load_evidence_batch(batch_dir):
    path = Path(batch_dir)
    files = sorted(path.glob("video_*.json"))
    videos = []
    for file_path in files:
        payload = json.loads(file_path.read_text(encoding="utf-8"))
        videos.append({
            "video_id": str(payload.get("video_id") or ""),
            "title": str(payload.get("title") or ""),
            "author": str(payload.get("author") or ""),
            "published_at": str(payload.get("published_at") or ""),
            "evidence_level": str(payload.get("evidence_level") or ""),
            "transcript_segment_count": len(
                payload.get("transcript_segments") or []
            ),
            "focus_stocks": list(payload.get("focus_stocks") or []),
            "questions": list(payload.get("questions") or []),
            "alias_resolution": dict(
                payload.get("alias_resolution") or {}
            ),
            "errors": list(payload.get("errors") or []),
            "content_sha256": str(payload.get("content_sha256") or ""),
        })
    if not videos:
        raise ValueError("no_evidence_files")
    return {"batch_id": path.name, "videos": videos}


def select_evidence_batch(inbox, batch_id=""):
    inbox = Path(inbox).resolve()
    explicit = str(batch_id or "").strip()
    if explicit:
        if not BATCH_ID_RE.fullmatch(explicit):
            raise ValueError("invalid_batch_id")
        path = (inbox / explicit).resolve()
        if path.parent != inbox:
            raise ValueError("invalid_batch_id")
        if not path.is_dir() or not any(path.glob("video_*.json")):
            raise ValueError("batch_not_found")
        return load_evidence_batch(path)
    batches = [
        path for path in inbox.glob("batch_*")
        if path.is_dir() and any(path.glob("video_*.json"))
    ]
    if not batches:
        raise ValueError("no_evidence_batch")
    return load_evidence_batch(
        max(batches, key=lambda path: path.name)
    )


class DouyinExtractionService:
    def __init__(self, project_root, runner=None):
        self.project_root = Path(project_root).resolve()
        self.adapter = DouyinExtractionAdapter(self.project_root)
        self.runner = runner or subprocess.run

    def plan(self, urls, output_dir=None, ocr=False):
        if output_dir is None:
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            output_dir = (
                self.project_root / "research" / "inbox"
                / ("batch_live_" + stamp)
            )
        return self.adapter.plan(urls, output_dir, ocr=ocr)

    def extract(self, urls, output_dir, ocr=False, timeout=1800):
        plan = self.plan(urls, output_dir, ocr=ocr)
        result = self.runner(
            plan["command"],
            cwd=str(self.project_root),
            timeout=timeout,
        )
        if int(getattr(result, "returncode", 1)) != 0:
            try:
                partial = load_evidence_batch(output_dir)
            except Exception:
                partial = None
            usable = [
                video for video in (partial or {}).get("videos") or []
                if int(video.get("transcript_segment_count") or 0) > 0
                and not video.get("errors")
            ]
            if usable:
                partial["partial"] = True
                return partial
            detail = (
                str(getattr(result, "stderr", "") or "").strip()
                or str(getattr(result, "stdout", "") or "").strip()
                or "returncode={}".format(getattr(result, "returncode", "?"))
            )
            raise RuntimeError(
                "douyin_extract_failed: " + detail[:220]
            )
        return load_evidence_batch(output_dir)


def build_batch_report(batch):
    videos = list((batch or {}).get("videos") or [])
    transcript_segments = sum(
        int(video.get("transcript_segment_count") or 0)
        for video in videos
    )
    stock_mentions = []
    stock_aggregates = {}
    question_count = 0
    error_count = 0
    alias_resolutions = []
    rejected_alias_resolutions = []
    non_stock_mentions = []
    for video in videos:
        focus_stocks = list(video.get("focus_stocks") or [])
        stock_mentions.extend(focus_stocks)
        for stock in focus_stocks:
            code = str(stock.get("code") or "")
            name = str(stock.get("name") or "")
            raw_name = str(
                stock.get("raw_name")
                or name
                or code
            )
            mapping_status = str(
                stock.get("mapping_status") or "unknown"
            )
            key = (code or raw_name, mapping_status)
            item = stock_aggregates.setdefault(key, {
                "code": code,
                "name": name,
                "raw_name": raw_name,
                "mapping_status": mapping_status,
                "mapping_source": str(
                    stock.get("mapping_source")
                    or ("deterministic" if code else "")
                ),
                "evidence_keys": set(),
                "authors": set(),
                "video_ids": set(),
            })
            mapping_source = str(stock.get("mapping_source") or "")
            if (
                mapping_source == "model_resolved"
                or not item.get("mapping_source")
            ):
                item["mapping_source"] = mapping_source or (
                    "deterministic" if code else ""
                )
            if video.get("author"):
                item["authors"].add(str(video["author"]))
            if video.get("video_id"):
                item["video_ids"].add(str(video["video_id"]))
            if mapping_status == "unique" and code:
                item["evidence_keys"].add((
                    str(video.get("video_id") or ""),
                    code,
                ))
            else:
                item["evidence_keys"].add((
                    str(video.get("video_id") or ""),
                    str(
                        stock.get("raw_name")
                        or stock.get("name")
                        or code
                    ),
                ))
        question_count += len(video.get("questions") or [])
        error_count += len(video.get("errors") or [])
        alias_resolution = (
            video.get("alias_resolution")
            if isinstance(video.get("alias_resolution"), dict)
            else {}
        )
        alias_resolutions.extend(
            item
            for item in alias_resolution.get("resolutions") or []
            if isinstance(item, dict)
        )
        rejected_alias_resolutions.extend(
            item
            for item in alias_resolution.get("rejected") or []
            if isinstance(item, dict)
        )
        non_stock_mentions.extend(
            item
            for item in alias_resolution.get("non_stock_mentions") or []
            if isinstance(item, dict)
        )
    unique_codes = {
        str(stock.get("code") or "")
        for stock in stock_mentions
        if stock.get("code")
        and stock.get("mapping_status") == "unique"
    }
    ambiguous_count = sum(
        1
        for stock in stock_mentions
        if stock.get("mapping_status") == "ambiguous"
    )
    model_resolved_count = sum(
        1
        for item in alias_resolutions
        if item.get("decision") == "specific_stock"
        and item.get("validation_status") == "accepted"
    )
    authors = sorted({
        str(video.get("author") or "")
        for video in videos
        if video.get("author")
    })
    knowledge_cutoff = max(
        (
            str(video.get("published_at") or "")
            for video in videos
            if video.get("published_at")
        ),
        default="",
    )
    summary = (
        f"批次{batch.get('batch_id') or '未知'}"
        f"{'部分完成' if error_count else ''}："
        f"{len(videos)}个视频，转写{transcript_segments}段，"
        f"重点股票提及{len(stock_mentions)}条，"
        f"唯一映射{len(unique_codes)}只，"
        f"歧义{ambiguous_count}条，"
        f"待确认{question_count}项，"
        f"模型辅助消歧{model_resolved_count}条，"
        f"非股票统称{len(non_stock_mentions)}条，"
        f"错误{error_count}项。"
    )
    return {
        "summary": summary,
        "batch_id": batch.get("batch_id") or "",
        "video_count": len(videos),
        "transcript_segment_count": transcript_segments,
        "stock_mention_count": len(stock_mentions),
        "unique_stock_count": len(unique_codes),
        "ambiguous_stock_count": ambiguous_count,
        "model_resolved_count": model_resolved_count,
        "non_stock_mention_count": len(non_stock_mentions),
        "non_stock_mentions": non_stock_mentions,
        "alias_resolution": {
            "schema_version": 1,
            "resolver_version": "contextual_alias_v1",
            "resolutions": alias_resolutions,
            "rejected": rejected_alias_resolutions,
            "non_stock_mentions": non_stock_mentions,
        },
        "question_count": question_count,
        "error_count": error_count,
        "authors": authors,
        "knowledge_cutoff": knowledge_cutoff,
        "source_refs": [
            "research/inbox/" + str(batch.get("batch_id") or "")
            + ":video_" + str(video.get("video_id") or "")
            + ":" + str(video.get("content_sha256") or "")
            for video in videos
            if video.get("video_id")
        ],
        "focus_stocks": [
            {
                "mention_count": len(item["evidence_keys"]),
                "authors": sorted(item["authors"]),
                **{
                    key: value
                    for key, value in item.items()
                    if key not in {
                        "mention_count",
                        "authors",
                        "evidence_keys",
                    }
                },
                "video_ids": sorted(item["video_ids"]),
            }
            for _, item in sorted(stock_aggregates.items())
        ],
        "videos": [
            {
                "video_id": str(video.get("video_id") or ""),
                "title": str(video.get("title") or ""),
                "author": str(video.get("author") or ""),
                "published_at": str(video.get("published_at") or ""),
                "evidence_level": str(video.get("evidence_level") or ""),
                "content_sha256": str(video.get("content_sha256") or ""),
            }
            for video in videos
        ],
        "recommended_action": "observe_only",
        "not_a_trade_instruction": True,
    }


class ResearchBatchAgentRuntime:
    def __init__(self, reader, sandbox_path):
        self.reader = reader
        self.sandbox = ResearchSandboxStore(sandbox_path)
        try:
            parameters = inspect.signature(reader).parameters.values()
            self.reader_accepts_inputs = any(
                parameter.kind in {
                    parameter.POSITIONAL_ONLY,
                    parameter.POSITIONAL_OR_KEYWORD,
                    parameter.VAR_POSITIONAL,
                }
                for parameter in parameters
            )
        except (TypeError, ValueError):
            self.reader_accepts_inputs = False

    def _timestamp(self):
        return datetime.now().astimezone().isoformat(timespec="seconds")

    def run(self, agent_id, contract):
        inputs = dict(contract.get("inputs") or {})
        now = self._timestamp()
        yield {
            "agent_id": agent_id,
            "stage": "research_batch_snapshot",
            "current_step": "读取最新抖音证据批次",
            "progress_signature": "research:batch",
            "heartbeat_at": now,
            "last_progress_at": now,
        }
        try:
            batch = (
                self.reader(inputs)
                if self.reader_accepts_inputs
                else self.reader()
            )
            report = build_batch_report(batch)
            run_id = str(contract.get("run_id") or "run_unknown")
            self.sandbox.save_batch(run_id, batch, report)
        except Exception as exc:
            yield {
                "agent_id": agent_id,
                "error": {
                    "code": "research_batch_failed",
                    "message": str(exc)[:160],
                },
                "heartbeat_at": self._timestamp(),
                "last_progress_at": self._timestamp(),
            }
            return
        yield {
            "agent_id": agent_id,
            "stage": "completed",
            "current_step": "批量研究候选生成完成",
            "progress_signature": "completed",
            "heartbeat_at": self._timestamp(),
            "last_progress_at": self._timestamp(),
            "result": {
                "status": "succeeded",
                "summary": report["summary"],
                "artifact_type": "research_batch_candidate",
                "artifact_content": report,
                "evidence_refs": [
                    "research/inbox:latest_batch",
                    "research_sandbox.db:batch_records",
                ],
            },
        }


class ResearchLiveAgentRuntime:
    def __init__(self, extractor, sandbox_path):
        self.extractor = extractor
        self.sandbox = ResearchSandboxStore(sandbox_path)

    def _timestamp(self):
        return datetime.now().astimezone().isoformat(timespec="seconds")

    def run(self, agent_id, contract):
        inputs = contract.get("inputs") or {}
        if not inputs.get("confirmed"):
            yield {
                "agent_id": agent_id,
                "error": {
                    "code": "confirmation_required",
                    "message": "实时提取需要用户明确确认",
                },
                "heartbeat_at": self._timestamp(),
                "last_progress_at": self._timestamp(),
            }
            return
        urls = list(inputs.get("urls") or [])
        output_dir = Path(str(inputs.get("output_dir") or ""))
        now = self._timestamp()
        yield {
            "agent_id": agent_id,
            "stage": "starting_extraction",
            "current_step": "启动抖音证据提取",
            "progress_signature": "research:live:start",
            "heartbeat_at": now,
            "last_progress_at": now,
        }
        try:
            batch = self.extractor(
                urls,
                output_dir,
                ocr=bool(inputs.get("ocr")),
            )
            report = build_batch_report(batch)
            run_id = str(contract.get("run_id") or "run_unknown")
            self.sandbox.save_batch(run_id, batch, report)
        except Exception as exc:
            detail = str(exc).strip() or type(exc).__name__
            yield {
                "agent_id": agent_id,
                "error": {
                    "code": "live_extraction_failed",
                    "message": detail[:160],
                },
                "heartbeat_at": self._timestamp(),
                "last_progress_at": self._timestamp(),
            }
            return
        yield {
            "agent_id": agent_id,
            "stage": "completed",
            "current_step": "实时证据提取完成",
            "progress_signature": "completed",
            "heartbeat_at": self._timestamp(),
            "last_progress_at": self._timestamp(),
            "result": {
                "status": "succeeded",
                "summary": report["summary"],
                "artifact_type": "research_live_candidate",
                "artifact_content": report,
                "evidence_refs": ["research/inbox:live_batch"],
            },
        }


__all__ = [
    "BATCH_ID_RE",
    "DouyinExtractionAdapter",
    "DouyinExtractionService",
    "load_evidence_batch",
    "ResearchBatchAgentRuntime",
    "ResearchLiveAgentRuntime",
    "select_evidence_batch",
    "build_batch_report",
]
