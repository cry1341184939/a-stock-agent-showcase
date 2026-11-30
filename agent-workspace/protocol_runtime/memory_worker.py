from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path


WORKSPACE = Path(__file__).resolve().parents[1]
if str(WORKSPACE) not in sys.path:
    sys.path.insert(0, str(WORKSPACE))

from harness.memory.adapter import default_memory_db
from harness.memory.contracts import MemoryError
from harness.memory.service import MemoryService


def _safe_error(code, message):
    return {
        "ok": False,
        "error": {
            "code": str(code),
            "message": str(message),
        },
    }


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Agent 记忆 JSON Worker"
    )
    parser.add_argument("--db", default="")
    args = parser.parse_args(argv)
    db_path = Path(
        args.db
        or os.environ.get("A_STOCK_MEMORY_DB")
        or default_memory_db()
    ).expanduser().resolve()
    try:
        raw = sys.stdin.buffer.read().decode("utf-8")
        request = json.loads(raw)
        if not isinstance(request, dict):
            raise ValueError("request_invalid")
        service = MemoryService(db_path)
        command = str(request.get("command") or "")
        payload = request.get("payload") or {}
        if command == "memory_migration_preview":
            result = {
                "ok": True,
                "command": command,
                "data": service.preview_migration(payload),
            }
        elif command == "memory_migration_confirm":
            result = {
                "ok": True,
                "command": command,
                "data": service.confirm_migration(
                    payload.get("action_id"),
                    payload.get("confirmation_phrase"),
                ),
            }
        else:
            result = service.dispatch(command, payload)
    except MemoryError as exc:
        result = _safe_error(exc.code, exc.message)
        result["error"]["details"] = exc.details
    except Exception as exc:
        result = _safe_error(
            "memory_worker_crash",
            "记忆子进程异常退出",
        )
        result["error"]["details"] = {
            "errorType": type(exc).__name__,
        }
    sys.stdout.buffer.write(
        json.dumps(
            result,
            ensure_ascii=False,
            default=str,
        ).encode("utf-8")
    )
    sys.stdout.buffer.flush()


if __name__ == "__main__":
    main()
