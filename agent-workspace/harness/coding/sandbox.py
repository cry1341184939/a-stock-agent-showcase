from __future__ import annotations

import hashlib
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath


ALLOWED_EXECUTABLES = frozenset({
    "python",
    "python.exe",
    "node",
    "node.exe",
    "npm",
    "npm.cmd",
    "pnpm",
    "pnpm.cmd",
    "git",
    "git.exe",
})
FORBIDDEN_EXECUTABLES = frozenset({
    "powershell",
    "powershell.exe",
    "pwsh",
    "pwsh.exe",
    "cmd",
    "cmd.exe",
    "bash",
    "sh",
    "rm",
    "rm.exe",
    "del",
    "rmdir",
})
SHELL_TOKEN_RE = re.compile(r"(&&|\|\||[;`]|\$\(|[<>])")
ENV_KEY_RE = re.compile(r"^[A-Z_][A-Z0-9_]{0,63}$")
SAFE_ENV_KEYS = frozenset({
    "CI",
    "NO_COLOR",
    "NODE_ENV",
    "PYTHONHASHSEED",
    "PYTHONUNBUFFERED",
})
GIT_READ_SUBCOMMANDS = frozenset({
    "status",
    "diff",
    "rev-parse",
    "ls-files",
    "show",
    "log",
})


def _normalized_cwd(value):
    text = str(value or ".").strip().replace("\\", "/")
    if text.startswith("/") or re.match(r"^[A-Za-z]:/", text):
        raise ValueError("cwd_absolute")
    pure = PurePosixPath(text or ".")
    if any(part == ".." for part in pure.parts):
        raise ValueError("cwd_escape")
    return str(pure)


@dataclass(frozen=True)
class CommandSpec:
    command_id: str
    phase: str
    argv: tuple[str, ...]
    cwd: str = "."
    timeout_seconds: int = 60
    expected_exit_codes: tuple[int, ...] = (0,)
    network: bool = False
    max_output_bytes: int = 200 * 1024
    env: dict = field(default_factory=dict)

    def __post_init__(self):
        if not re.fullmatch(
            r"^[A-Za-z0-9_-]{1,96}$",
            str(self.command_id or ""),
        ):
            raise ValueError("command_id_invalid")
        if not str(self.phase or "").strip():
            raise ValueError("command_phase_required")
        argv = tuple(str(item) for item in (self.argv or ()))
        if not argv:
            raise ValueError("command_argv_required")
        executable = Path(argv[0]).name.casefold()
        if executable in FORBIDDEN_EXECUTABLES:
            raise ValueError("executable_forbidden")
        if executable not in ALLOWED_EXECUTABLES:
            raise ValueError("executable_not_allowed")
        if any(SHELL_TOKEN_RE.search(item) for item in argv):
            raise ValueError("shell_token_forbidden")
        if executable in {
            "python",
            "python.exe",
        } and "-c" in argv:
            raise ValueError("inline_code_forbidden")
        if executable in {
            "node",
            "node.exe",
        } and any(item in {"-e", "--eval"} for item in argv):
            raise ValueError("inline_code_forbidden")
        if executable in {"git", "git.exe"}:
            subcommand = next(
                (
                    item for item in argv[1:]
                    if not str(item).startswith("-")
                ),
                "",
            )
            if subcommand not in GIT_READ_SUBCOMMANDS:
                raise ValueError("git_subcommand_forbidden")
        env = {}
        for key, value in dict(self.env or {}).items():
            key = str(key).strip().upper()
            if key not in SAFE_ENV_KEYS or not ENV_KEY_RE.fullmatch(key):
                raise ValueError("env_key_forbidden")
            env[key] = str(value)
        expected = tuple(
            int(item) for item in (self.expected_exit_codes or (0,))
        )
        if not expected:
            raise ValueError("expected_exit_codes_required")
        object.__setattr__(self, "argv", argv)
        object.__setattr__(self, "cwd", _normalized_cwd(self.cwd))
        object.__setattr__(
            self,
            "timeout_seconds",
            max(1, min(int(self.timeout_seconds or 60), 1800)),
        )
        object.__setattr__(self, "expected_exit_codes", expected)
        object.__setattr__(
            self,
            "max_output_bytes",
            max(256, min(int(self.max_output_bytes or 204800), 2 * 1024 * 1024)),
        )
        object.__setattr__(self, "env", env)


class SandboxRunner:
    def __init__(self, *, executor=None, policy=None):
        self.executor = executor
        self.policy = policy or ALLOWED_EXECUTABLES

    def validate(self, spec, worktree_root):
        root = Path(worktree_root).expanduser().resolve()
        if not root.is_dir():
            raise ValueError("worktree_not_directory")
        cwd = (root / spec.cwd).resolve()
        if cwd != root and root not in cwd.parents:
            raise ValueError("cwd_escape")
        if spec.network:
            raise ValueError("network_forbidden")
        executable = Path(spec.argv[0]).name.casefold()
        if executable not in self.policy:
            raise ValueError("executable_not_allowed")
        return {
            "worktree_root": str(root),
            "cwd": str(cwd),
            "network": False,
        }

    @staticmethod
    def _text(value):
        if isinstance(value, bytes):
            return value.decode("utf-8", errors="replace")
        return str(value or "")

    def _bounded(self, value, limit):
        text = self._text(value)
        raw = text.encode("utf-8")
        if len(raw) <= limit:
            return text, False, hashlib.sha256(raw).hexdigest()
        tail = raw[-limit:].decode("utf-8", errors="replace")
        return tail, True, hashlib.sha256(raw).hexdigest()

    def run(self, spec, worktree_root):
        context = self.validate(spec, worktree_root)
        if self.executor is None:
            return {
                "ok": False,
                "status": "sandbox_unavailable",
                "command_id": spec.command_id,
                "phase": spec.phase,
                "retryable": False,
                "stdout": "",
                "stderr": "",
            }
        try:
            result = self.executor.run(
                spec,
                Path(context["worktree_root"]),
                spec.timeout_seconds,
            )
        except subprocess.TimeoutExpired:
            return {
                "ok": False,
                "status": "timed_out",
                "command_id": spec.command_id,
                "phase": spec.phase,
                "retryable": False,
                "stdout": "",
                "stderr": "",
            }
        except Exception as exc:
            return {
                "ok": False,
                "status": "failed",
                "command_id": spec.command_id,
                "phase": spec.phase,
                "retryable": False,
                "error_code": type(exc).__name__,
                "stdout": "",
                "stderr": str(exc)[:500],
            }
        returncode = int(getattr(result, "returncode", 1))
        stdout, stdout_truncated, stdout_hash = self._bounded(
            getattr(result, "stdout", ""),
            spec.max_output_bytes,
        )
        stderr, stderr_truncated, stderr_hash = self._bounded(
            getattr(result, "stderr", ""),
            spec.max_output_bytes,
        )
        passed = returncode in spec.expected_exit_codes
        return {
            "ok": passed,
            "status": "passed" if passed else "failed",
            "command_id": spec.command_id,
            "phase": spec.phase,
            "argv": list(spec.argv),
            "cwd": context["cwd"],
            "returncode": returncode,
            "expected_exit_codes": list(spec.expected_exit_codes),
            "stdout": stdout,
            "stderr": stderr,
            "stdout_hash": stdout_hash,
            "stderr_hash": stderr_hash,
            "stdout_truncated": stdout_truncated,
            "stderr_truncated": stderr_truncated,
            "retryable": False,
        }


class DockerCommandBuilder:
    def __init__(
        self,
        *,
        image,
        memory="512m",
        cpus="1",
        pids_limit=128,
    ):
        image = str(image or "").strip()
        if not image:
            raise ValueError("docker_image_required")
        self.image = image
        self.memory = str(memory)
        self.cpus = str(cpus)
        self.pids_limit = max(16, int(pids_limit))

    def build(self, spec, worktree_root):
        root = Path(worktree_root).expanduser().resolve()
        if not root.is_dir():
            raise ValueError("worktree_not_directory")
        container_cwd = "/workspace"
        if spec.cwd and spec.cwd != ".":
            container_cwd += "/" + spec.cwd
        command = [
            "docker",
            "run",
            "--rm",
            "--network",
            "none",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--pids-limit",
            str(self.pids_limit),
            "--memory",
            self.memory,
            "--cpus",
            self.cpus,
            "--tmpfs",
            "/tmp:rw,noexec,nosuid,size=64m",
            "--mount",
            f"type=bind,source={root},target=/workspace",
            "--workdir",
            container_cwd,
        ]
        for key, value in sorted(spec.env.items()):
            command.extend(["--env", key + "=" + value])
        command.extend([self.image, *spec.argv])
        return command


class DockerSandboxExecutor:
    def __init__(self, builder, runner):
        self.builder = builder
        self.runner = runner

    def run(self, spec, worktree_root, timeout):
        command = self.builder.build(spec, worktree_root)
        return self.runner(command, str(worktree_root), timeout)


__all__ = [
    "ALLOWED_EXECUTABLES",
    "CommandSpec",
    "DockerCommandBuilder",
    "DockerSandboxExecutor",
    "SandboxRunner",
]
