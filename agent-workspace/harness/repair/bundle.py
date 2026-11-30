from __future__ import annotations

from .contracts import (
    freeze_bundle,
    validate_bundle,
    validate_frozen_bundle,
)


def validate_execution_steps(bundle: dict) -> bool:
    for step in bundle.get("execution_steps") or []:
        if "command" in step:
            raise ValueError("command_arguments_required")
        if not isinstance(step.get("arguments", []), list):
            raise ValueError("command_arguments_required")
    return True


def reject_red_resources(bundle: dict) -> bool:
    return validate_bundle(bundle)


__all__ = [
    "freeze_bundle",
    "validate_bundle",
    "validate_frozen_bundle",
    "validate_execution_steps",
    "reject_red_resources",
]
