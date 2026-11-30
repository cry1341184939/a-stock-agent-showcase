from __future__ import annotations

import os
import shutil
from pathlib import Path

from .worktrees import WorktreeManager


def _default_lab_root():
    appdata = Path(
        os.environ.get(
            "APPDATA",
            str(Path.home() / "AppData" / "Roaming"),
        )
    )
    return (
        appdata
        / "agent-workspace"
        / "workspace-data"
        / "coding_lab"
    )


class CodingLabService:
    def __init__(self, *, env=None, git_runner=None):
        self.env = dict(os.environ if env is None else env)
        self.lab_root = Path(
            self.env.get("A_STOCK_CODING_LAB_ROOT")
            or _default_lab_root()
        ).expanduser().resolve()
        repo = str(
            self.env.get("A_STOCK_CODING_LAB_REPO") or ""
        ).strip()
        self.repo_path = (
            Path(repo).expanduser().resolve() if repo else None
        )
        self.worktree_enabled = (
            str(
                self.env.get("A_STOCK_CODING_WORKTREE_ENABLED")
                or ""
            ).strip().lower()
            in {"1", "true", "yes"}
        )
        self.sandbox_backend = str(
            self.env.get("A_STOCK_CODING_SANDBOX") or ""
        ).strip().lower()
        self.gui_bridge = str(
            self.env.get("A_STOCK_COMPUTER_USE_BRIDGE") or ""
        ).strip()
        self.worktrees = WorktreeManager(
            self.lab_root,
            git_runner=git_runner,
            allow_create=self.worktree_enabled,
        )

    def _repo_status(self):
        if self.repo_path is None:
            return {
                "status": "not_configured",
                "message": "未配置独立Coding实验仓",
            }
        if not self.repo_path.is_dir():
            return {
                "status": "missing",
                "message": "Coding实验仓不存在",
            }
        try:
            probe = self.worktrees.inspect_repo(self.repo_path)
        except Exception as exc:
            return {
                "status": "unavailable",
                "message": str(exc)[:200],
            }
        return {
            "status": "clean" if probe["clean"] else "dirty",
            "base_commit": probe["head"],
            "clean": bool(probe["clean"]),
        }

    def status(self):
        repo = self._repo_status()
        sandbox_available = (
            self.sandbox_backend == "docker"
            and shutil.which("docker") is not None
        )
        gui_available = bool(
            self.gui_bridge
            and Path(self.gui_bridge).expanduser().exists()
        )
        repo_ready = repo.get("status") == "clean"
        return {
            "ok": True,
            "enabled": repo_ready,
            "labRoot": str(self.lab_root),
            "repoConfigured": self.repo_path is not None,
            "repo": repo,
            "worktreeCreationEnabled": bool(
                self.worktree_enabled and repo_ready
            ),
            "sandbox": {
                "backend": self.sandbox_backend or "none",
                "available": sandbox_available,
                "isolation": (
                    "docker_contract"
                    if sandbox_available
                    else "unavailable"
                ),
            },
            "gui": {
                "available": gui_available,
                "bridgeConfigured": bool(self.gui_bridge),
                "isolation": (
                    "external_sandbox_required"
                    if gui_available
                    else "unavailable"
                ),
            },
            "policy": {
                "realWorktreeCreation": "explicit_opt_in",
                "guiAutomation": "sandbox_only",
                "productionWrite": "forbidden",
                "mergeDeploy": "forbidden",
            },
        }


__all__ = ["CodingLabService"]
