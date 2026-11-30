from __future__ import annotations

from modules.ai_model_config import (
    DEFAULT_CODING_AI_MODEL,
    DEFAULT_CODING_REASONING_EFFORT,
)


def runtime_coding_hermes_provider():
    return {
        "baseUrl": "",
        "apiKey": "",
        "model": DEFAULT_CODING_AI_MODEL,
        "reasoningEffort": DEFAULT_CODING_REASONING_EFFORT,
    }


def runtime_coding_model():
    return DEFAULT_CODING_AI_MODEL


def runtime_coding_reasoning_effort():
    return DEFAULT_CODING_REASONING_EFFORT


def review_coding_release_change(context):
    return {
        "ok": False,
        "verdict": "revise",
        "summary": "Public showcase does not bundle the production reviewer.",
        "failures": ["reviewer_not_configured"],
        "checks": [],
    }


def leader_ladder_research(context):
    return {
        "ok": False,
        "error": "demo_model_disabled",
    }


def plan_repair_next(context):
    return {
        "ok": False,
        "error": "demo_model_disabled",
    }


def verify_repair_bundle(context):
    return {
        "ok": False,
        "error": "demo_model_disabled",
    }


__all__ = [
    "leader_ladder_research",
    "plan_repair_next",
    "review_coding_release_change",
    "runtime_coding_hermes_provider",
    "runtime_coding_model",
    "runtime_coding_reasoning_effort",
    "verify_repair_bundle",
]
