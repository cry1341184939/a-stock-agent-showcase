# -*- coding: utf-8 -*-
"""Harness Run 状态机、阶段编排和本地持久化。"""
from __future__ import annotations

import json
import os
import threading
import uuid
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path

from . import demo, models, policy, replay as replay_module
from .contracts import FINAL_RUN_STATUSES, canonical_json, stable_hash
from .state_store import StateStore
from .tools import ToolRegistry
from .trace_store import TraceStore


@dataclass(frozen=True)
class RunResult:
    run_id: str
    status: str
    completed_stages: list
    output: dict

    def to_dict(self):
        return {
            "schema_version": 1,
            "run_id": self.run_id,
            "status": self.status,
            "completed_stages": list(self.completed_stages),
            "output": self.output,
        }


class HarnessEngine:
    def __init__(self, root, tools=None, policy_engine=None):
        self.root = Path(root)
        self.states = StateStore(self.root / "states")
        self.tools = tools or ToolRegistry()
        self.policy = policy_engine or policy
        self._runs = {}
        self._idempotency_path = self.root / "idempotency.json"
        self._idempotency = self._load_idempotency()

    def _now(self):
        return datetime.now().astimezone().isoformat(timespec="seconds")

    def _run_path(self, run_id):
        return self.root / "runs" / (str(run_id) + ".json")

    def _load_idempotency(self):
        try:
            payload = json.loads(
                self._idempotency_path.read_text(encoding="utf-8")
            )
            return {
                str(key): str(value)
                for key, value in payload.items()
                if key and value
            }
        except Exception:
            return {}

    def _save_idempotency(self):
        self._idempotency_path.parent.mkdir(
            parents=True,
            exist_ok=True,
        )
        temp = self._idempotency_path.with_suffix(".json.tmp")
        temp.write_text(
            canonical_json(self._idempotency),
            encoding="utf-8",
        )
        os.replace(temp, self._idempotency_path)

    def _trace_store(self, run_id):
        return TraceStore(
            self.root / "traces" / (str(run_id) + ".jsonl")
        )

    def _save_run(self, run):
        path = self._run_path(run.run_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(".json.tmp")
        temp.write_text(canonical_json(run.to_dict()), encoding="utf-8")
        os.replace(temp, path)
        self._runs[run.run_id] = run

    def create_run(self, scenario_id, idempotency_key):
        if idempotency_key in self._idempotency:
            run_id = self._idempotency[idempotency_key]
            try:
                payload = json.loads(
                    self._run_path(run_id).read_text(encoding="utf-8")
                )
                run = models.Run(**{
                    key: value
                    for key, value in payload.items()
                    if key != "schema_version"
                })
                self._runs[run.run_id] = run
                return run
            except Exception:
                self._idempotency.pop(idempotency_key, None)
        scenario = demo.load_scenario(scenario_id)
        run = models.Run(
            run_id="run_" + uuid.uuid4().hex,
            scenario_id=scenario_id,
            scenario_hash=stable_hash(scenario),
            idempotency_key=idempotency_key,
            created_at=self._now(),
        )
        self._idempotency[idempotency_key] = run.run_id
        self._save_idempotency()
        self._save_run(run)
        self.states.save(models.State(
            run_id=run.run_id,
            scenario_hash=run.scenario_hash,
            updated_at=self._now(),
        ))
        return run

    def run_stages(self, run_id, stages=None):
        run = self._runs.get(run_id)
        if run is None:
            try:
                run = models.Run(**{
                    key: value
                    for key, value in json.loads(
                        self._run_path(run_id).read_text(encoding="utf-8")
                    ).items()
                    if key != "schema_version"
                })
            except Exception as exc:
                raise ValueError("run_not_found") from exc
            self._runs[run_id] = run
        state = self.states.load(run_id, run.scenario_hash)
        scenario = demo.load_scenario(run.scenario_id)
        if run.status in FINAL_RUN_STATUSES:
            return RunResult(
                run_id=run_id,
                status=run.status,
                completed_stages=list(state.completed_stages),
                output=state.tool_results,
            )
        selected = [
            stage for stage in list(stages or scenario["stages"])
            if stage not in state.completed_stages
        ]
        trace = self._trace_store(run_id)
        for stage in selected:
            trace.append({
                "run_id": run_id,
                "kind": "stage",
                "actor": "engine",
                "status": "started",
                "summary": demo.stage_label(stage),
            })
            result = demo.execute_stage(
                stage,
                state,
                self.tools,
                self.policy,
            )
            if not result.ok:
                trace.append({
                    "run_id": run_id,
                    "kind": "error",
                    "actor": "tool",
                    "status": "failed",
                    "summary": result.error_message,
                    "payload": {"error_code": result.error_code},
                })
                state = replace(state, stage=stage, updated_at=self._now())
                self.states.save(state)
                run = replace(
                    run,
                    status="failed",
                    updated_at=self._now(),
                    terminal_reason=result.error_code,
                )
                self._save_run(run)
                return RunResult(
                    run_id=run_id,
                    status="failed",
                    completed_stages=list(state.completed_stages),
                    output={"error_code": result.error_code},
                )
            state = replace(
                state,
                stage=stage,
                completed_stages=list(state.completed_stages) + [stage],
                tool_results={
                    **state.tool_results,
                    stage: result.to_dict(),
                },
                updated_at=self._now(),
            )
            self.states.save(state)
            trace.append({
                "run_id": run_id,
                "kind": "stage",
                "actor": "engine",
                "status": "succeeded",
                "summary": demo.stage_label(stage) + "完成",
                "payload": result.output,
            })
        if len(state.completed_stages) == len(scenario["stages"]):
            run = replace(
                run,
                status="succeeded",
                updated_at=self._now(),
            )
            self._save_run(run)
            return RunResult(
                run_id=run_id,
                status="succeeded",
                completed_stages=list(state.completed_stages),
                output=state.tool_results,
            )
        return RunResult(
            run_id=run_id,
            status="running",
            completed_stages=list(state.completed_stages),
            output=state.tool_results,
        )

    def run_to_completion(self, run_id):
        return self.run_stages(run_id)

    def start_async(self, run_id):
        def worker():
            try:
                self.run_to_completion(run_id)
            except Exception:
                trace = self._trace_store(run_id)
                trace.append({
                    "run_id": run_id,
                    "kind": "error",
                    "actor": "engine",
                    "status": "failed",
                    "summary": "Run 执行失败",
                })

        thread = threading.Thread(target=worker, daemon=True)
        thread.start()
        return thread

    def snapshot(self, run_id):
        state = self.states.load(run_id)
        run = self._runs.get(run_id)
        if run is None:
            try:
                payload = json.loads(
                    self._run_path(run_id).read_text(encoding="utf-8")
                )
                run = models.Run(**{
                    key: value
                    for key, value in payload.items()
                    if key != "schema_version"
                })
            except Exception as exc:
                raise ValueError("run_not_found") from exc
        return {
            "run": run.to_dict(),
            "state": state.to_dict(),
            "trace": self._trace_store(run_id).read(),
        }

    def cancel(self, run_id):
        run = self._runs.get(run_id)
        if run is None:
            payload = json.loads(
                self._run_path(run_id).read_text(encoding="utf-8")
            )
            run = models.Run(**{
                key: value
                for key, value in payload.items()
                if key != "schema_version"
            })
        run = replace(
            run,
            status="cancelled",
            updated_at=self._now(),
            terminal_reason="user_cancelled",
        )
        self._save_run(run)
        return run

    def resume(self, run_id):
        scenario = demo.load_scenario(
            self.snapshot(run_id)["run"]["scenario_id"]
        )
        state = self.states.load(run_id)
        remaining = [
            stage for stage in scenario["stages"]
            if stage not in state.completed_stages
        ]
        return self.run_stages(run_id, stages=remaining)

    def replay(self, run_id):
        snapshot = self.snapshot(run_id)
        source_result = snapshot["state"].get("tool_results") or {}
        scenario_id = snapshot["run"]["scenario_id"]
        replay_key = "replay_" + uuid.uuid4().hex
        replay_run = self.create_run(scenario_id, replay_key)
        replay_result = self.run_to_completion(replay_run.run_id)
        report = replay_module.compare_results(
            source_result,
            replay_result.output,
        )
        return {
            "ok": True,
            "sourceRunId": run_id,
            "replayRunId": replay_run.run_id,
            "report": report.to_dict(),
        }


__all__ = ["HarnessEngine", "RunResult"]
