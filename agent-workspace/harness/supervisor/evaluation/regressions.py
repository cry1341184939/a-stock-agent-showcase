from __future__ import annotations

from pathlib import Path

from .contracts import RegressionManifest


MANIFEST_PATH = (
    Path(__file__).resolve().parent
    / "regressions"
    / "v1.json"
)


def default_manifest():
    return RegressionManifest.load(MANIFEST_PATH)


__all__ = ["MANIFEST_PATH", "default_manifest"]
