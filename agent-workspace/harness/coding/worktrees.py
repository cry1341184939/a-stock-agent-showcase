from __future__ import annotations

import hashlib
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path


DEFAULT_PROJECT_ROOT = Path(__file__).resolve().parents[3]


def git_cli_environment():
    """清理宿主注入的临时Git配置，只保留受控基础变量。"""
    env = dict(os.environ)
    for key in tuple(env):
        if (
            key == "GIT_CONFIG_COUNT"
            or key.startswith("GIT_CONFIG_KEY_")
            or key.startswith("GIT_CONFIG_VALUE_")
            or key == "GIT_CONFIG_PARAMETERS"
        ):
            env.pop(key, None)
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


@dataclass(frozen=True)
class GitResult:
    returncode: int
    stdout: str
    stderr: str


class SubprocessGitRunner:
    def __call__(self, argv, cwd, timeout):
        env = git_cli_environment()
        completed = subprocess.run(
            list(argv),
            cwd=str(cwd),
            input=b"",
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=float(timeout),
            check=False,
            shell=False,
            env=env,
        )
        return GitResult(
            returncode=int(completed.returncode),
            stdout=completed.stdout.decode("utf-8", errors="replace"),
            stderr=completed.stderr.decode("utf-8", errors="replace"),
        )


def _resolved(path):
    return Path(path).expanduser().resolve()


def _is_within(path, root):
    path = _resolved(path)
    root = _resolved(root)
    return path == root or root in path.parents


class WorktreeManager:
    def __init__(
        self,
        lab_root,
        *,
        git_runner=None,
        allow_create=False,
        protected_roots=None,
        timeout_seconds=30,
    ):
        self.lab_root = _resolved(lab_root)
        self.git_runner = git_runner or SubprocessGitRunner()
        self.allow_create = bool(allow_create)
        roots = protected_roots
        if roots is None:
            roots = (DEFAULT_PROJECT_ROOT,)
        self.protected_roots = tuple(_resolved(item) for item in roots)
        self.timeout_seconds = max(1.0, float(timeout_seconds))

    def inspect_repo(self, repo_path):
        repo = self._check_repo_allowed(repo_path)
        return self.probe(repo)

    def _run(self, repo, args, *, check=True):
        argv = ["git", "-C", str(_resolved(repo)), *list(args)]
        result = self.git_runner(
            argv,
            _resolved(repo),
            self.timeout_seconds,
        )
        if check and int(getattr(result, "returncode", 1)) != 0:
            detail = str(getattr(result, "stderr", "") or "").strip()
            raise ValueError(
                "git_command_failed:" + detail[:200]
            )
        return result

    def probe(self, repo_path):
        repo = _resolved(repo_path)
        if not repo.is_dir():
            raise ValueError("repo_not_directory")
        root_result = self._run(
            repo,
            ["rev-parse", "--show-toplevel"],
        )
        root = _resolved(str(root_result.stdout).strip())
        if root != repo:
            raise ValueError("repo_root_mismatch")
        head_result = self._run(repo, ["rev-parse", "HEAD"])
        head = str(head_result.stdout).strip()
        if len(head) < 7:
            raise ValueError("base_commit_invalid")
        status_result = self._run(
            repo,
            ["status", "--porcelain=v1", "--untracked-files=all"],
        )
        status_text = str(status_result.stdout or "")
        return {
            "ok": True,
            "repo_path": str(repo),
            "head": head,
            "clean": not bool(status_text.strip()),
            "status": status_text,
        }

    def _check_repo_allowed(self, repo):
        repo = _resolved(repo)
        if not _is_within(repo, self.lab_root):
            for protected in self.protected_roots:
                if _is_within(repo, protected) or _is_within(
                    protected,
                    repo,
                ):
                    raise ValueError("protected_repo")
        return repo

    def prepare(self, mission):
        if not self.allow_create:
            raise ValueError("worktree_creation_disabled")
        repo = self._check_repo_allowed(mission.repo_path)
        baseline = self.probe(repo)
        if not baseline["clean"]:
            raise ValueError("repo_not_clean")
        worktree = (
            self.lab_root
            / "worktrees"
            / mission.mission_id
            / "coder"
        ).resolve()
        if not _is_within(worktree, self.lab_root):
            raise ValueError("worktree_path_escape")
        if worktree.exists():
            raise ValueError("worktree_already_exists")
        worktree.parent.mkdir(parents=True, exist_ok=True)
        self._run(
            repo,
            [
                "worktree",
                "add",
                "--detach",
                str(worktree),
                mission.base_ref,
            ],
        )
        worktree_baseline = self.probe(worktree)
        if not worktree_baseline["clean"]:
            raise ValueError("worktree_not_clean")
        return {
            "ok": True,
            "mission_id": mission.mission_id,
            "repo_path": str(repo),
            "worktree_path": str(worktree),
            "base_ref": mission.base_ref,
            "base_commit": baseline["head"],
            "clean": True,
        }

    def collect_bundle(self, session):
        worktree = _resolved(session["worktree_path"])
        if not _is_within(worktree, self.lab_root):
            raise ValueError("worktree_path_escape")
        status = self._run(
            worktree,
            ["status", "--porcelain=v1", "--untracked-files=all"],
        )
        diff = self._run(
            worktree,
            [
                "diff",
                "--binary",
                "--no-ext-diff",
                "--no-color",
            ],
        )
        stat = self._run(
            worktree,
            ["diff", "--stat", "--no-color"],
        )
        check = self._run(
            worktree,
            ["diff", "--check"],
            check=False,
        )
        untracked = self._run(
            worktree,
            ["ls-files", "--others", "--exclude-standard"],
        )
        status_text = str(status.stdout or "")
        diff_text = str(diff.stdout or "")
        untracked_files = [
            line.strip()
            for line in str(untracked.stdout or "").splitlines()
            if line.strip()
        ]
        return {
            "ok": True,
            "mission_id": str(session.get("mission_id") or ""),
            "worktree_path": str(worktree),
            "base_commit": str(session.get("base_commit") or ""),
            "clean": (
                not status_text.strip()
                and not untracked_files
            ),
            "status": status_text,
            "diff": diff_text,
            "diff_hash": hashlib.sha256(
                diff_text.encode("utf-8")
            ).hexdigest(),
            "diff_stat": str(stat.stdout or ""),
            "diff_check_passed": int(check.returncode) == 0,
            "diff_check_error": str(check.stderr or "").strip(),
            "untracked_files": untracked_files,
        }

    def cleanup(self, session):
        bundle = self.collect_bundle(session)
        worktree = _resolved(session["worktree_path"])
        if not bundle["clean"]:
            return {
                "ok": True,
                "preserved": True,
                "reason": "worktree_has_uncommitted_changes",
                "bundle": bundle,
            }
        repo = _resolved(session.get("repo_path") or worktree)
        self._run(repo, ["worktree", "remove", str(worktree)])
        return {
            "ok": True,
            "preserved": False,
            "reason": "clean_worktree_removed",
            "bundle": bundle,
        }


__all__ = [
    "DEFAULT_PROJECT_ROOT",
    "GitResult",
    "SubprocessGitRunner",
    "WorktreeManager",
]
