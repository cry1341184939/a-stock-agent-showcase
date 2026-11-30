from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

import uvicorn
from google.protobuf import json_format
from google.protobuf.struct_pb2 import Struct, Value
from starlette.applications import Starlette

from a2a.server.agent_execution.agent_executor import AgentExecutor
from a2a.server.agent_execution.context import RequestContext
from a2a.server.events.event_queue import EventQueue
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes import (
    create_agent_card_routes,
    create_jsonrpc_routes,
)
from a2a.server.tasks.inmemory_task_store import InMemoryTaskStore
from a2a.server.tasks.task_updater import TaskUpdater
from a2a.types import (
    AgentCapabilities,
    AgentCard,
    AgentInterface,
    AgentProvider,
    AgentSkill,
    Part,
    Task,
    TaskState,
    TaskStatus,
)

from protocol_runtime.sources import ReadOnlySources


class ReadonlyAgentExecutor(AgentExecutor):
    def __init__(self, sources):
        self.sources = sources
        self.running_tasks = set()

    async def cancel(self, context, event_queue):
        task_id = context.task_id
        if task_id in self.running_tasks:
            self.running_tasks.remove(task_id)
        updater = TaskUpdater(
            event_queue=event_queue,
            task_id=task_id or "",
            context_id=context.context_id or "",
        )
        await updater.cancel()

    async def execute(self, context, event_queue):
        user_message = context.message
        task_id = context.task_id
        context_id = context.context_id
        if not user_message or not task_id or not context_id:
            return
        self.running_tasks.add(task_id)
        await event_queue.enqueue_event(
            Task(
                id=task_id,
                context_id=context_id,
                status=TaskStatus(
                    state=TaskState.TASK_STATE_SUBMITTED
                ),
                history=[user_message],
            )
        )
        updater = TaskUpdater(
            event_queue=event_queue,
            task_id=task_id,
            context_id=context_id,
        )
        await updater.start_work(
            message=updater.new_agent_message(
                parts=[Part(text="正在执行只读检查")]
            )
        )
        try:
            request = self._parse_request(context.get_user_input())
            result = self.sources.dispatch(
                request.get("action"),
                request.get("params") or {},
            )
            structured = Struct()
            json_format.ParseDict(result, structured)
            structured_value = Value()
            structured_value.struct_value.CopyFrom(structured)
            await updater.add_artifact(
                parts=[
                    Part(
                        data=structured_value,
                        media_type="application/json",
                    )
                ],
                artifact_id="astock-readonly-result",
                name="result",
                last_chunk=True,
            )
            if task_id in self.running_tasks:
                await updater.complete()
        except Exception as exc:
            await updater.failed(
                message=updater.new_agent_message(
                    parts=[
                        Part(
                            text=(
                                "只读检查失败："
                                + type(exc).__name__
                                + ":"
                                + str(exc)[:160]
                            )
                        )
                    ]
                )
            )
        finally:
            self.running_tasks.discard(task_id)

    def _parse_request(self, text):
        text = str(text or "").strip()
        if not text:
            raise ValueError("input_required")
        try:
            payload = json.loads(text)
        except ValueError:
            payload = {"action": text}
        if not isinstance(payload, dict):
            raise ValueError("request_must_be_object")
        action = str(payload.get("action") or "").strip()
        params = payload.get("params") or {}
        if not action:
            raise ValueError("action_required")
        if not isinstance(params, dict):
            raise ValueError("params_must_be_object")
        return {"action": action, "params": params}


def build_agent_card(host, port):
    return AgentCard(
        name="A股只读研究Agent",
        description="提供工作台、数据库和研究库的只读检查。",
        provider=AgentProvider(
            organization="a-stock-watchdog",
            url="http://127.0.0.1",
        ),
        version="1.0.0",
        capabilities=AgentCapabilities(
            streaming=False,
            push_notifications=False,
        ),
        default_input_modes=["text"],
        default_output_modes=["text", "application/json"],
        skills=[
            AgentSkill(
                id="astock_readonly_inspect",
                name="A股只读检查",
                description=(
                    "接受database_health、workspace_snapshot、"
                    "research_summary和minute_window动作。"
                ),
                tags=["readonly", "astock"],
                examples=[
                    '{"action":"database_health"}',
                    '{"action":"minute_window","params":'
                    '{"code":"600000","limit":20}}',
                ],
                input_modes=["text"],
                output_modes=["text", "application/json"],
            )
        ],
        supported_interfaces=[
            AgentInterface(
                url=f"http://{host}:{port}/a2a/jsonrpc",
                protocol_binding="JSONRPC",
                protocol_version="1.0",
            )
        ],
    )


def build_app(sources, host="127.0.0.1", port=8902):
    if host not in {"127.0.0.1", "localhost"}:
        raise ValueError("A2A Server只允许绑定回环地址")
    card = build_agent_card(host, port)
    handler = DefaultRequestHandler(
        agent_executor=ReadonlyAgentExecutor(sources),
        task_store=InMemoryTaskStore(),
        agent_card=card,
    )
    routes = [
        *create_agent_card_routes(card),
        *create_jsonrpc_routes(
            handler,
            rpc_url="/a2a/jsonrpc",
            enable_v0_3_compat=True,
        ),
    ]
    return Starlette(routes=routes)


def _project_root():
    return Path(__file__).resolve().parents[2]


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="A股只读A2A Agent"
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8902)
    args = parser.parse_args(argv)
    sources = ReadOnlySources(_project_root())
    app = build_app(
        sources,
        host=args.host,
        port=args.port,
    )
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=args.port,
        log_level="info",
    )
    asyncio.run(uvicorn.Server(config).serve())


if __name__ == "__main__":
    main()
