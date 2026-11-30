from __future__ import annotations

import re


DEFAULT_AI_MODEL = "demo-agent"
DEFAULT_CODING_AI_MODEL = "demo-coder"
DEFAULT_REASONING_EFFORT = "high"
DEFAULT_CODING_REASONING_EFFORT = "medium"
SUPPORTED_REASONING_EFFORTS = (
    "none",
    "minimal",
    "low",
    "medium",
    "high",
    "xhigh",
    "max",
    "ultra",
)
MODEL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$")


def normalize_ai_model(value, *, fallback=None):
    text = str(value or "").strip()
    if MODEL_ID_RE.fullmatch(text):
        return text
    fallback_text = str(fallback or "").strip()
    if MODEL_ID_RE.fullmatch(fallback_text):
        return fallback_text
    return DEFAULT_AI_MODEL


def normalize_reasoning_effort(
    value,
    *,
    fallback=DEFAULT_REASONING_EFFORT,
):
    aliases = {
        "off": "none",
        "disabled": "none",
        "extra_high": "xhigh",
        "extra-high": "xhigh",
        "highest": "max",
    }
    text = str(value or "").strip().lower()
    text = aliases.get(text, text)
    if text in SUPPORTED_REASONING_EFFORTS:
        return text
    fallback_text = str(fallback or "").strip().lower()
    fallback_text = aliases.get(fallback_text, fallback_text)
    if fallback_text in SUPPORTED_REASONING_EFFORTS:
        return fallback_text
    return DEFAULT_REASONING_EFFORT


__all__ = [
    "DEFAULT_AI_MODEL",
    "DEFAULT_CODING_AI_MODEL",
    "DEFAULT_CODING_REASONING_EFFORT",
    "DEFAULT_REASONING_EFFORT",
    "SUPPORTED_REASONING_EFFORTS",
    "normalize_ai_model",
    "normalize_reasoning_effort",
]
