from __future__ import annotations


EMPTY_PARAMETERS = {
    "type": "object",
    "properties": {},
    "additionalProperties": False,
}

TOOL_SPECS = (
    {
        "name": "coding_read",
        "description": "读取当前 Coding Mission 允许路径内的文本文件。",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "start_line": {"type": "integer"},
                "max_lines": {"type": "integer"},
            },
            "required": ["path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "coding_search",
        "description": "在当前 Coding Mission 允许路径内搜索文本。",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "paths": {
                    "type": "array",
                    "items": {"type": "string"},
                },
                "max_results": {"type": "integer"},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "coding_apply_edits",
        "description": (
            "在 WSL Worktree 内创建、删除或精确替换允许路径文件。"
            "replace 要求 old 唯一匹配；create 不得覆盖已有文件；"
            "delete 是整文件删除，要求 old 唯一匹配且 new 为空，"
            "空文件只允许old空串。"
            "同一批次同一路径只能出现一次；多段修改必须合并。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "edits": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 12,
                    "items": {
                        "type": "object",
                        "properties": {
                            "path": {"type": "string"},
                            "change_type": {
                                "type": "string",
                                "enum": [
                                    "create",
                                    "delete",
                                    "replace",
                                ],
                            },
                            "old": {"type": "string"},
                            "new": {"type": "string"},
                        },
                        "required": ["path"],
                        "additionalProperties": False,
                    },
                },
            },
            "required": ["edits"],
            "additionalProperties": False,
        },
    },
    {
        "name": "coding_run_tests",
        "description": (
            "运行 Mission 中预先登记的测试命令；不接受任意命令。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "command_id": {"type": "string"},
            },
            "required": ["command_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "coding_collect_diff",
        "description": "收集当前 WSL Worktree 的 Diff、变更路径和哈希。",
        "parameters": EMPTY_PARAMETERS,
    },
)

TOOL_NAMES = tuple(
    str(spec["name"]) for spec in TOOL_SPECS
)
ALLOWED_ARGUMENTS = {
    str(spec["name"]): frozenset(
        (spec["parameters"].get("properties") or {}).keys()
    )
    for spec in TOOL_SPECS
}
