from __future__ import annotations


DISPLAY_TIME_FIELDS = (
    "now_at",
    "snapshot_at",
    "last_written_at",
    "last_verified_at",
)


def build_display_times(
    now_at,
    snapshot_at,
    last_written_at,
    last_verified_at="unknown",
):
    return {
        "now_at": str(now_at or "unknown"),
        "snapshot_at": str(snapshot_at or "unknown"),
        "last_written_at": str(last_written_at or "unknown"),
        "last_verified_at": str(last_verified_at or "unknown"),
    }


__all__ = ["DISPLAY_TIME_FIELDS", "build_display_times"]
