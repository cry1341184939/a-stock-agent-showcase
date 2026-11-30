from __future__ import annotations

import base64
import getpass
import hashlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path, PurePosixPath


MISSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,96}$")
MAX_PATCH_BYTES = 1024 * 1024
MAX_READ_BYTES = 512 * 1024
MAX_OUTPUT_BYTES = 256 * 1024
TEXT_SUFFIXES = frozenset({
    ".c",
    ".cfg",
    ".conf",
    ".css",
    ".env.example",
    ".html",
    ".ini",
    ".js",
    ".json",
    ".jsx",
    ".md",
    ".mjs",
    ".ps1",
    ".py",
    ".sql",
    ".toml",
    ".ts",
    ".tsx",
    ".txt",
    ".yaml",
    ".yml",
})
FORBIDDEN_PATH_PARTS = frozenset({
    ".git",
    ".env",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    "__pycache__",
    "backups",
    "cache",
    "data",
    "data_store.db",
    "dist",
    "governance.db",
    "logs",
    "node_modules",
    "output",
    "repair_runs",
    "research",
})


def _canonical(value):
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )


def _hash_bytes(value):
    return hashlib.sha256(value).hexdigest()


def _sha_file(path):
    if not path.is_file():
        return ""
    return _hash_bytes(path.read_bytes())


def _remove_tree(path):
    def make_writable_and_retry(function, target, _error):
        try:
            os.chmod(target, stat.S_IRUSR | stat.S_IWUSR)
        except OSError:
            pass
        function(target)

    shutil.rmtree(path, onerror=make_writable_and_retry)


def _uses_crlf(data):
    return b"\r\n" in data and b"\n" not in data.replace(b"\r\n", b"")


def _windows_mount_present():
    return os.path.ismount("/mnt/c")


def _safe_relative(value):
    text = str(value or "").strip().replace("\\", "/")
    if not text:
        raise ValueError("path_required")
    if text.startswith("/") or re.match(r"^[A-Za-z]:/", text):
        raise ValueError("path_absolute")
    pure = PurePosixPath(text)
    if any(part in {"", ".", ".."} for part in pure.parts):
        raise ValueError("path_escape")
    normalized = str(pure)
    lowered = normalized.casefold()
    if any(
        part.casefold() in FORBIDDEN_PATH_PARTS
        for part in pure.parts
    ):
        raise ValueError("path_protected")
    if any(lowered.endswith(suffix) for suffix in (
        ".db", ".db-shm", ".db-wal", ".key", ".pem", ".p12", ".pfx",
        ".pyc",
    )):
        raise ValueError("path_protected")
    return normalized


def _within(path, root):
    path = Path(path).resolve()
    root = Path(root).resolve()
    return path == root or root in path.parents


def git_cli_environment():
    """清理宿主注入的临时Git配置，避免WSL/Windows Git解析失败。"""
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


def _run_git(repo, args, *, timeout=60):
    completed = subprocess.run(
        ["git", "-C", str(repo), *list(args)],
        cwd=str(repo),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
        check=False,
        shell=False,
        env=git_cli_environment(),
    )
    return {
        "ok": completed.returncode == 0,
        "returncode": int(completed.returncode),
        "stdout": completed.stdout.decode("utf-8", errors="replace"),
        "stderr": completed.stderr.decode("utf-8", errors="replace"),
    }


def _command_version(argv):
    try:
        completed = subprocess.run(
            list(argv),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=10,
            check=False,
            shell=False,
            env=git_cli_environment(),
        )
        return {
            "ok": completed.returncode == 0,
            "version": (
                completed.stdout.decode(
                    "utf-8",
                    errors="replace",
                ).strip()
                if completed.returncode == 0
                else ""
            ),
        }
    except Exception:
        return {"ok": False, "version": ""}


class WslWorker:
    def __init__(self, root=None, node_modules_cache=None):
        self.root = Path(
            root
            or os.environ.get("A_STOCK_CODING_WSL_ROOT")
            or (Path.home() / ".astock-coding")
        ).expanduser().resolve()
        self.missions_root = self.root / "missions"
        self.node_modules_cache = Path(
            node_modules_cache
            or os.environ.get(
                "A_STOCK_CODING_NODE_MODULES_CACHE"
            )
            or "/opt/astock-coding/deps/agent-workspace/node_modules"
        ).expanduser()

    def _mission_root(self, mission_id):
        mission_id = str(mission_id or "").strip()
        if not MISSION_ID_RE.fullmatch(mission_id):
            raise ValueError("mission_id_invalid")
        path = (self.missions_root / mission_id).resolve()
        if not _within(path, self.missions_root):
            raise ValueError("mission_path_escape")
        return path

    def _mission(self, mission_id):
        root = self._mission_root(mission_id)
        meta_path = root / "meta.json"
        if not meta_path.is_file():
            raise KeyError("mission_not_found")
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        worktree = (root / "repo").resolve()
        if not _within(worktree, root):
            raise ValueError("worktree_path_escape")
        return root, worktree, meta

    @staticmethod
    def _allowed(relative, allowed_paths):
        relative = str(relative).replace("\\", "/")
        for allowed in allowed_paths:
            allowed = str(allowed or "").replace("\\", "/").rstrip("/")
            if not allowed:
                continue
            if relative == allowed or relative.startswith(allowed + "/"):
                return True
        return False

    @staticmethod
    def _safe_extract(archive_path, destination):
        with tarfile.open(archive_path, "r:gz") as archive:
            members = archive.getmembers()
            for member in members:
                name = member.name.replace("\\", "/")
                pure = PurePosixPath(name)
                if (
                    pure.is_absolute()
                    or ".." in pure.parts
                    or not name.startswith("repo/")
                ):
                    raise ValueError("snapshot_archive_escape")
                if member.issym() or member.islnk():
                    raise ValueError("snapshot_archive_link_forbidden")
            archive.extractall(destination)

    def _list_files(self, worktree):
        rows = []
        for path in sorted(worktree.rglob("*")):
            if not path.is_file() or path.is_symlink():
                continue
            if ".git" in path.parts:
                continue
            relative = path.relative_to(worktree).as_posix()
            try:
                _safe_relative(relative)
            except ValueError:
                continue
            rows.append({
                "path": relative,
                "bytes": path.stat().st_size,
            })
            if len(rows) >= 3000:
                break
        return rows

    def _search(self, worktree, query, max_results=50, paths=None):
        needle = str(query or "").strip()
        if not needle:
            raise ValueError("search_query_required")
        matches = []
        if paths:
            items = []
            for relative in paths:
                normalized = _safe_relative(relative)
                target = (worktree / normalized).resolve()
                if not _within(target, worktree) or not target.is_file():
                    continue
                items.append({
                    "path": normalized,
                    "bytes": target.stat().st_size,
                })
        else:
            items = self._list_files(worktree)
        for item in items:
            path = worktree / item["path"]
            if item["bytes"] > MAX_READ_BYTES:
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            for line_number, line in enumerate(text.splitlines(), 1):
                if needle.casefold() in line.casefold():
                    matches.append({
                        "path": item["path"],
                        "line": line_number,
                        "text": line[:500],
                    })
                    if len(matches) >= max(1, min(int(max_results), 200)):
                        return matches
        return matches

    def _network_isolated(self):
        try:
            completed = subprocess.run(
                [
                    "unshare",
                    "--user",
                    "--map-root-user",
                    "--net",
                    "true",
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=10,
                check=False,
                shell=False,
            )
        except Exception:
            return False
        return completed.returncode == 0

    def health(self):
        try:
            completed = subprocess.run(
                [
                    "git" if os.name == "nt" else "/usr/bin/git",
                    "--version",
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=10,
                check=False,
                shell=False,
                env=git_cli_environment(),
            )
            result = {
                "ok": completed.returncode == 0,
                "stdout": completed.stdout.decode(
                    "utf-8",
                    errors="replace",
                ),
                "stderr": completed.stderr.decode(
                    "utf-8",
                    errors="replace",
                ),
            }
        except Exception as exc:
            result = {
                "ok": False,
                "stdout": "",
                "stderr": str(exc)[:200],
            }
        mounted = _windows_mount_present()
        network_isolated = self._network_isolated()
        node = _command_version([
            "node" if os.name == "nt" else "/usr/bin/node",
            "--version",
        ])
        pnpm = _command_version([
            "pnpm" if os.name == "nt" else "/usr/bin/pnpm",
            "--version",
        ])
        return {
            "ok": (
                result["ok"]
                and not mounted
                and network_isolated
                and sys.version_info >= (3, 10)
            ),
            "status": "ready" if (
                result["ok"]
                and not mounted
                and network_isolated
                and sys.version_info >= (3, 10)
            ) else "degraded",
            "python": sys.version.split()[0],
            "git": result["stdout"].strip(),
            "user": getpass.getuser(),
            "node_version": node["version"],
            "pnpm_version": pnpm["version"],
            "node_modules_present": self.node_modules_cache.is_dir(),
            "windows_mount_present": mounted,
            "network_isolated": network_isolated,
            "root": str(self.root),
        }

    def bootstrap(self, payload):
        mission_id = str(payload.get("mission_id") or "").strip()
        archive_text = str(payload.get("archive_b64") or "")
        allowed_paths = list(payload.get("allowed_paths") or [])
        if not archive_text:
            raise ValueError("snapshot_archive_required")
        allowed_paths = [
            _safe_relative(item)
            for item in allowed_paths
        ]
        root = self._mission_root(mission_id)
        if root.exists():
            worktree = root / "repo"
            if worktree.is_dir():
                probe = _run_git(worktree, ["rev-parse", "HEAD"])
                if probe["ok"]:
                    return {
                        "ok": True,
                        "mission_id": mission_id,
                        "worktree_path": str(worktree),
                        "base_commit": probe["stdout"].strip(),
                        "reused": True,
                    }
            raise ValueError("mission_already_exists")
        root.mkdir(parents=True)
        temp_archive = root / "source.tar.gz"
        temp_archive.write_bytes(base64.b64decode(archive_text))
        extract_root = root / ".bootstrap"
        extract_root.mkdir()
        self._safe_extract(temp_archive, extract_root)
        (extract_root / "repo").rename(root / "repo")
        shutil.rmtree(extract_root)
        temp_archive.unlink()
        worktree = root / "repo"
        _run_git(worktree, ["init"])
        exclude_path = worktree / ".git" / "info" / "exclude"
        exclude_path.parent.mkdir(parents=True, exist_ok=True)
        existing_exclude = (
            exclude_path.read_text(encoding="utf-8")
            if exclude_path.is_file()
            else ""
        )
        exclude_path.write_text(
            existing_exclude.rstrip()
            + (
                "\nagent-workspace/node_modules/\n"
                "agent-workspace/dist/\n"
                "agent-workspace/output/\n"
                "__pycache__/\n"
                "*.py[cod]\n"
                ".pytest_cache/\n"
                ".ruff_cache/\n"
                ".mypy_cache/\n"
            ),
            encoding="utf-8",
        )
        node_modules_linked = False
        node_modules_target = (
            worktree / "agent-workspace" / "node_modules"
        )
        if (
            self.node_modules_cache.is_dir()
            and node_modules_target.parent.is_dir()
            and not node_modules_target.exists()
        ):
            os.symlink(
                self.node_modules_cache,
                node_modules_target,
                target_is_directory=True,
            )
            node_modules_linked = True
        _run_git(worktree, ["config", "user.name", "AStock Coding Lab"])
        _run_git(worktree, [
            "config",
            "user.email",
            "coding-lab@local.invalid",
        ])
        _run_git(worktree, ["add", "-A"])
        committed = _run_git(worktree, ["commit", "-m", "snapshot baseline"])
        if not committed["ok"]:
            raise RuntimeError("snapshot_commit_failed")
        head = _run_git(worktree, ["rev-parse", "HEAD"])
        meta = {
            "mission_id": mission_id,
            "allowed_paths": allowed_paths,
            "registry": str(payload.get("registry") or ""),
            "node_modules_cache": str(self.node_modules_cache),
            "node_modules_linked": node_modules_linked,
            "created_at": datetime_now(),
        }
        (root / "meta.json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return {
            "ok": True,
            "mission_id": mission_id,
            "worktree_path": str(worktree),
            "base_commit": head["stdout"].strip(),
            "reused": False,
            "node_modules_linked": node_modules_linked,
        }

    def repo_patch(self, mission_id, diff="", edits=None):
        _root, worktree, meta = self._mission(mission_id)
        if edits is not None:
            if str(diff or "").strip():
                return {
                    "ok": False,
                    "error": "patch_payload_ambiguous",
                }
            return self.repo_apply_edits(mission_id, edits)
        text = str(diff or "")
        if not text or len(text.encode("utf-8")) > MAX_PATCH_BYTES:
            raise ValueError("patch_invalid_or_too_large")
        changed = self._patch_paths(text)
        if any(
            not self._allowed(path, meta.get("allowed_paths") or [])
            for path in changed
        ):
            return {
                "ok": False,
                "error": "patch_path_not_allowed",
                "changed_paths": changed,
            }
        crlf_paths = set()
        for relative in changed:
            target = worktree / relative
            if target.is_file() and _uses_crlf(target.read_bytes()):
                crlf_paths.add(relative)
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="",
            suffix=".diff",
            delete=False,
        ) as handle:
            handle.write(text)
            patch_path = handle.name
        try:
            check = _run_git(
                worktree,
                [
                    "apply",
                    "--recount",
                    "--ignore-space-change",
                    "--check",
                    patch_path,
                ],
            )
            if not check["ok"]:
                return {
                    "ok": False,
                    "error": "patch_check_failed",
                    "stderr": check["stderr"][:2000],
                }
            applied = _run_git(
                worktree,
                [
                    "apply",
                    "--recount",
                    "--ignore-space-change",
                    patch_path,
                ],
            )
            if not applied["ok"]:
                return {
                    "ok": False,
                    "error": "patch_apply_failed",
                    "stderr": applied["stderr"][:2000],
                }
            status = _run_git(
                worktree,
                ["status", "--porcelain=v1", "--untracked-files=all"],
            )
            actual_changed = []
            for line in status["stdout"].splitlines():
                if len(line) < 4:
                    continue
                path = line[3:].strip()
                if " -> " in path:
                    path = path.split(" -> ", 1)[1]
                actual_changed.append(path.replace("\\", "/"))
            if any(
                not self._allowed(path, meta.get("allowed_paths") or [])
                for path in actual_changed
            ):
                _run_git(worktree, ["apply", "--reverse", patch_path])
                return {
                    "ok": False,
                    "error": "patch_path_not_allowed",
                    "changed_paths": actual_changed,
                }
            for relative in crlf_paths & set(actual_changed):
                target = worktree / relative
                if target.is_file():
                    data = target.read_bytes().replace(
                        b"\r\n",
                        b"\n",
                    ).replace(b"\n", b"\r\n")
                    target.write_bytes(data)
            return {
                "ok": True,
                "changed_paths": actual_changed,
                "summary": "应用Patch成功",
            }
        finally:
            Path(patch_path).unlink(missing_ok=True)

    def repo_write(self, mission_id, path, content):
        _root, worktree, meta = self._mission(mission_id)
        relative = _safe_relative(path)
        if not self._allowed(
            relative,
            meta.get("allowed_paths") or [],
        ):
            return {
                "ok": False,
                "error": "path_not_allowed",
                "path": relative,
            }
        if not isinstance(content, str):
            raise ValueError("content_required")
        data = content.encode("utf-8")
        if len(data) > MAX_PATCH_BYTES:
            raise ValueError("content_too_large")
        target = (worktree / relative).resolve()
        if not _within(target, worktree):
            raise ValueError("path_escape")
        created = not target.exists()
        if target.exists() and not target.is_file():
            raise ValueError("target_not_file")
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.is_file() and _uses_crlf(target.read_bytes()):
            data = data.replace(b"\r\n", b"\n").replace(
                b"\n",
                b"\r\n",
            )
        temp_path = ""
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb",
                dir=str(target.parent),
                prefix="." + target.name + ".",
                suffix=".tmp",
                delete=False,
            ) as handle:
                temp_path = handle.name
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, target)
        finally:
            if temp_path:
                Path(temp_path).unlink(missing_ok=True)
        return {
            "ok": True,
            "path": relative,
            "created": created,
            "bytes": len(data),
            "sha256": _hash_bytes(data),
            "summary": "创建文件成功" if created else "重写文件成功",
        }

    @staticmethod
    def _atomic_write_bytes(target, data):
        target = Path(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        temp_path = ""
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb",
                dir=str(target.parent),
                prefix="." + target.name + ".",
                suffix=".tmp",
                delete=False,
            ) as handle:
                temp_path = handle.name
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, target)
        finally:
            if temp_path:
                Path(temp_path).unlink(missing_ok=True)

    def repo_apply_edits(self, mission_id, edits):
        _root, worktree, meta = self._mission(mission_id)
        # 保持旧结构化编辑入口1..20条的兼容上限。
        if not isinstance(edits, list) or not edits or len(edits) > 20:
            return {
                "ok": False,
                "error": "structured_edits_required",
            }
        prepared = {}
        originals = {}
        changed_paths = []
        for edit in edits:
            if not isinstance(edit, dict):
                return {
                    "ok": False,
                    "error": "structured_edit_invalid",
                }
            relative = _safe_relative(edit.get("path"))
            if relative in prepared:
                return {
                    "ok": False,
                    "error": "structured_edit_path_duplicate",
                    "path": relative,
                }
            if not self._allowed(
                relative,
                meta.get("allowed_paths") or [],
            ):
                return {
                    "ok": False,
                    "error": "path_not_allowed",
                    "path": relative,
                }
            change_type = str(
                edit.get("change_type") or "replace"
            ).strip().lower()
            if change_type not in {"create", "delete", "replace"}:
                return {
                    "ok": False,
                    "error": "structured_edit_change_type_invalid",
                    "path": relative,
                }
            target = (worktree / relative).resolve()
            if not _within(target, worktree):
                return {
                    "ok": False,
                    "error": "path_escape",
                    "path": relative,
                }
            if target.exists() and not target.is_file():
                return {
                    "ok": False,
                    "error": "target_not_file",
                    "path": relative,
                }
            original = target.read_bytes() if target.is_file() else None
            old = edit.get("old")
            new = edit.get("new")
            if change_type == "create":
                if original is not None:
                    return {
                        "ok": False,
                        "error": "structured_edit_target_exists",
                        "path": relative,
                    }
                if old not in (None, ""):
                    return {
                        "ok": False,
                        "error": "structured_edit_invalid",
                        "path": relative,
                    }
                if not isinstance(new, str):
                    return {
                        "ok": False,
                        "error": "structured_edit_invalid",
                        "path": relative,
                    }
                # create是新文件，按调用方UTF-8字节落盘，不继承其他文件换行。
                result_bytes = new.encode("utf-8")
                if len(result_bytes) > MAX_PATCH_BYTES:
                    return {
                        "ok": False,
                        "error": "structured_edit_too_large",
                        "path": relative,
                    }
            else:
                if original is None:
                    return {
                        "ok": False,
                        "error": "structured_edit_not_found",
                        "path": relative,
                    }
                try:
                    original_text = original.decode("utf-8")
                except UnicodeDecodeError:
                    return {
                        "ok": False,
                        "error": "binary_file_forbidden",
                        "path": relative,
                    }
                content = (
                    original_text
                    .replace("\r\n", "\n")
                    .replace("\r", "\n")
                )
                old_text = (
                    old.replace("\r\n", "\n").replace("\r", "\n")
                    if isinstance(old, str)
                    else old
                )
                new_text = (
                    new.replace("\r\n", "\n").replace("\r", "\n")
                    if isinstance(new, str)
                    else new
                )
                if change_type == "delete":
                    if not isinstance(old, str):
                        return {
                            "ok": False,
                            "error": "structured_edit_invalid",
                            "path": relative,
                        }
                    if new not in (None, ""):
                        return {
                            "ok": False,
                            "error": "structured_edit_invalid",
                            "path": relative,
                        }
                    # delete必须显式提供old；空文件只能传空串，
                    # 非空文件必须唯一命中，避免误删。
                    matches = (
                        content.count(old_text)
                        if isinstance(old_text, str) and old_text
                        else 0
                    )
                    if content and matches != 1:
                        return {
                            "ok": False,
                            "error": (
                                "structured_edit_ambiguous"
                                if matches > 1
                                else (
                                    "structured_edit_invalid"
                                    if not old_text
                                    else "structured_edit_not_found"
                                )
                            ),
                            "path": relative,
                            "matches": matches,
                        }
                    if content and old_text != content:
                        return {
                            "ok": False,
                            "error": (
                                "structured_edit_full_content_required"
                            ),
                            "path": relative,
                        }
                    if not content and old not in (None, ""):
                        return {
                            "ok": False,
                            "error": "structured_edit_not_found",
                            "path": relative,
                        }
                    result_bytes = None
                else:
                    if (
                        not isinstance(old, str)
                        or not old
                        or not isinstance(new, str)
                    ):
                        return {
                            "ok": False,
                            "error": "structured_edit_invalid",
                            "path": relative,
                        }
                    matches = content.count(old_text)
                    if matches != 1:
                        return {
                            "ok": False,
                            "error": (
                                "structured_edit_ambiguous"
                                if matches > 1
                                else "structured_edit_not_found"
                            ),
                            "path": relative,
                            "matches": matches,
                        }
                    # old/new 替换不会自动补末尾换行；只有 old/new
                    # 自身显式包含换行时，终止符才会改变。
                    updated = content.replace(
                        old_text,
                        new_text,
                        1,
                    )
                    if updated == content:
                        return {
                            "ok": False,
                            "error": "structured_edit_no_change",
                            "path": relative,
                        }
                    if _uses_crlf(original):
                        updated = updated.replace("\n", "\r\n")
                    result_bytes = updated.encode("utf-8")
                    if len(result_bytes) > MAX_PATCH_BYTES:
                        return {
                            "ok": False,
                            "error": "structured_edit_too_large",
                            "path": relative,
                        }
            prepared[relative] = result_bytes
            originals[relative] = original

        for relative, data in prepared.items():
            original = originals[relative]
            if data is None or original is None or data != original:
                changed_paths.append(relative)
        changed_paths = sorted(set(changed_paths))
        if not changed_paths:
            return {
                "ok": False,
                "error": "structured_edits_no_change",
            }
        written_paths = []
        try:
            for relative, data in prepared.items():
                target = (worktree / relative).resolve()
                written_paths.append(relative)
                if data is None:
                    target.unlink(missing_ok=True)
                else:
                    self._atomic_write_bytes(target, data)
        except Exception as exc:
            rollback_errors = []
            for relative in written_paths:
                original = originals[relative]
                target = (worktree / relative).resolve()
                try:
                    if original is None:
                        target.unlink(missing_ok=True)
                    else:
                        self._atomic_write_bytes(target, original)
                except Exception as rollback_exc:
                    rollback_errors.append(
                        "{}:{}".format(
                            relative,
                            type(rollback_exc).__name__,
                        )
                    )
            return {
                "ok": False,
                "error": (
                    "structured_edit_rollback_failed"
                    if rollback_errors
                    else "structured_edit_write_failed"
                ),
                "detail": "{}: {}".format(
                    type(exc).__name__,
                    str(exc)[:200],
                ),
                "rollback_errors": rollback_errors,
            }
        return {
            "ok": True,
            "changed_paths": changed_paths,
            "summary": "原子应用结构化编辑成功",
        }

    def repo_delete(self, mission_id, path, old=None):
        edit = {
            "path": path,
            "change_type": "delete",
        }
        if old is not None:
            edit["old"] = old
        return self.repo_apply_edits(mission_id, [edit])

    @staticmethod
    def _patch_paths(diff):
        paths = set()
        for line in str(diff or "").splitlines():
            prefix = ""
            if line.startswith("+++ "):
                prefix = line[4:].split("\t", 1)[0].strip()
            elif line.startswith("--- "):
                prefix = line[4:].split("\t", 1)[0].strip()
            if not prefix or prefix == "/dev/null":
                continue
            if prefix.startswith("b/") or prefix.startswith("a/"):
                prefix = prefix[2:]
            prefix = prefix.strip('"')
            paths.add(_safe_relative(prefix))
        if not paths:
            raise ValueError("patch_paths_missing")
        return sorted(paths)

    def terminal_run(self, mission_id, command, timeout_seconds=900):
        _root, worktree, _meta = self._mission(mission_id)
        command = str(command or "").strip()
        if not command:
            raise ValueError("command_required")
        if not self._network_isolated():
            return {
                "ok": False,
                "error": "network_isolation_unavailable",
            }
        timeout = max(1, min(int(timeout_seconds or 300), 1800))
        env = {
            "HOME": str(Path.home()),
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "PYTHONUNBUFFERED": "1",
        }
        try:
            completed = subprocess.run(
                [
                    "unshare",
                    "--user",
                    "--map-root-user",
                    "--net",
                    "sh",
                    "-c",
                    'ip link set lo up && exec "$@"',
                    "sh",
                    "bash",
                    "-lc",
                    command,
                ],
                cwd=str(worktree),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=timeout,
                check=False,
                shell=False,
            )
        except subprocess.TimeoutExpired as exc:
            stdout = (exc.stdout or b"").decode(
                "utf-8", errors="replace"
            )[-MAX_OUTPUT_BYTES:]
            stderr = (exc.stderr or b"").decode(
                "utf-8", errors="replace"
            )[-MAX_OUTPUT_BYTES:]
            return {
                "ok": False,
                "status": "timed_out",
                "stdout": stdout,
                "stderr": stderr,
            }
        stdout = completed.stdout.decode(
            "utf-8", errors="replace"
        )[-MAX_OUTPUT_BYTES:]
        stderr = completed.stderr.decode(
            "utf-8", errors="replace"
        )[-MAX_OUTPUT_BYTES:]
        return {
            "ok": completed.returncode == 0,
            "returncode": int(completed.returncode),
            "stdout": stdout,
            "stderr": stderr,
        }

    def collect(self, mission_id):
        _root, worktree, meta = self._mission(mission_id)
        allowed_paths = [
            _safe_relative(item)
            for item in (meta.get("allowed_paths") or [])
        ]
        if not allowed_paths:
            raise ValueError("allowed_paths_required")
        stage_paths = []
        for path in allowed_paths:
            target = worktree / path
            tracked = _run_git(
                worktree,
                ["ls-files", "--error-unmatch", "--", path],
            )
            if target.exists() or tracked["ok"]:
                stage_paths.append(path)
        if not stage_paths:
            raise RuntimeError("git_stage_paths_missing")
        staged = _run_git(
            worktree,
            ["add", "-A", "--", *stage_paths],
        )
        if not staged["ok"]:
            raise RuntimeError("git_stage_failed")
        status = _run_git(
            worktree,
            [
                "diff", "--cached", "--name-only", "-z", "--no-renames",
                "HEAD", "--", *stage_paths,
            ],
        )
        if not status["ok"]:
            raise RuntimeError("git_diff_status_failed")
        tokens = [
            item for item in status["stdout"].split("\x00")
            if item
        ]
        changed_files = []
        changed_paths = []
        seen_paths = set()
        for token in tokens:
            path = _safe_relative(token)
            if path in seen_paths:
                continue
            seen_paths.add(path)
            changed_paths.append(path)
            if not self._allowed(path, meta.get("allowed_paths") or []):
                raise ValueError("changed_path_not_allowed:" + path)
            before_data = b""
            old = _run_git(worktree, ["show", "HEAD:" + path])
            target = worktree / path
            target_exists = target.is_file()
            if old["ok"]:
                before_data = (
                    old["stdout"].encode("utf-8")
                    if old["ok"] else b""
                )
                change_type = "replace" if target_exists else "delete"
            else:
                change_type = "create" if target_exists else "delete"
            after_data = target.read_bytes() if target_exists else b""
            content_text = None
            if target_exists and len(after_data) <= MAX_READ_BYTES:
                try:
                    content_text = after_data.decode("utf-8")
                except UnicodeDecodeError:
                    content_text = None
            changed_files.append({
                "path": path,
                "change_type": change_type,
                "before_sha256": _hash_bytes(before_data),
                "after_sha256": _hash_bytes(after_data),
                "content_text": content_text,
                "bytes": len(after_data),
            })
        diff = _run_git(
            worktree,
            [
                "diff", "--cached", "--binary", "--no-ext-diff",
                "--no-renames", "HEAD", "--", *stage_paths,
            ],
        )
        if not diff["ok"]:
            raise RuntimeError("git_diff_failed")
        diff_text = diff["stdout"]
        diff_hash = _hash_bytes(diff_text.encode("utf-8"))
        return {
            "ok": True,
            "mission_id": mission_id,
            "base_commit": (
                _run_git(worktree, ["rev-parse", "HEAD"])["stdout"].strip()
            ),
            "changed_files": changed_files,
            "changed_paths": [item["path"] for item in changed_files],
            "diff": diff_text,
            "diff_hash": diff_hash,
            "status": "|".join(changed_paths),
        }

    def cleanup(self, mission_id, discard=False):
        root = self._mission_root(mission_id)
        if root.exists():
            worktree = root / "repo"
            status = _run_git(
                worktree,
                ["status", "--porcelain=v1", "--untracked-files=all"],
                timeout=30,
            ) if worktree.is_dir() else {"stdout": ""}
            if status["stdout"].strip() and not discard:
                return {
                    "ok": True,
                    "preserved": True,
                    "reason": "worktree_has_changes",
                }
            _remove_tree(root)
        return {"ok": True, "preserved": False, "discarded": bool(discard)}

    def handle(self, payload):
        payload = dict(payload or {})
        action = str(payload.get("action") or "").strip()
        if action == "health":
            return self.health()
        if action == "bootstrap":
            return self.bootstrap(payload)
        mission_id = str(payload.get("mission_id") or "").strip()
        if action == "collect":
            return self.collect(mission_id)
        if action == "cleanup":
            return self.cleanup(
                mission_id,
                discard=bool(payload.get("discard")),
            )
        if action != "tool":
            raise ValueError("action_unknown")
        tool_name = str(payload.get("tool_name") or "").strip()
        arguments = dict(payload.get("arguments") or {})
        _root, worktree, meta = self._mission(mission_id)
        if tool_name == "repo.list":
            return {
                "ok": True,
                "files": self._list_files(worktree),
            }
        if tool_name == "repo.read":
            relative = _safe_relative(arguments.get("path"))
            if not self._allowed(relative, meta.get("allowed_paths") or []):
                return {
                    "ok": False,
                    "error": "path_not_allowed",
                }
            path = (worktree / relative).resolve()
            if not _within(path, worktree) or not path.is_file():
                return {"ok": False, "error": "file_not_found"}
            data = path.read_bytes()
            if len(data) > MAX_READ_BYTES:
                return {"ok": False, "error": "file_too_large"}
            try:
                text = data.decode("utf-8")
            except UnicodeDecodeError:
                return {"ok": False, "error": "binary_file_forbidden"}
            start = max(1, int(arguments.get("start_line") or 1))
            max_lines = max(
                1,
                min(int(arguments.get("max_lines") or 300), 1000),
            )
            lines = text.splitlines()
            selected = lines[start - 1:start - 1 + max_lines]
            return {
                "ok": True,
                "path": relative,
                "start_line": start,
                "total_lines": len(lines),
                "content": "\n".join(selected),
            }
        if tool_name == "repo.search":
            raw_paths = arguments.get("paths")
            search_paths = []
            if raw_paths not in (None, [], ()):
                if not isinstance(raw_paths, list):
                    return {
                        "ok": False,
                        "error": "search_paths_invalid",
                    }
                for raw_path in raw_paths:
                    relative = _safe_relative(raw_path)
                    if not self._allowed(
                        relative,
                        meta.get("allowed_paths") or [],
                    ):
                        return {
                            "ok": False,
                            "error": "search_path_not_allowed",
                            "path": relative,
                        }
                    search_paths.append(relative)
            return {
                "ok": True,
                "matches": self._search(
                    worktree,
                    arguments.get("query"),
                    arguments.get("max_results") or 50,
                    paths=search_paths,
                ),
            }
        if tool_name == "repo.patch":
            return self.repo_patch(
                mission_id,
                diff=arguments.get("diff"),
                edits=arguments.get("edits"),
            )
        if tool_name == "repo.write":
            return self.repo_write(
                mission_id,
                arguments.get("path"),
                arguments.get("content"),
            )
        if tool_name == "repo.apply_edits":
            return self.repo_apply_edits(
                mission_id,
                arguments.get("edits"),
            )
        if tool_name == "repo.delete":
            return self.repo_delete(
                mission_id,
                arguments.get("path"),
                arguments.get("old"),
            )
        if tool_name == "terminal.run":
            return self.terminal_run(
                mission_id,
                arguments.get("command"),
                arguments.get("timeout_seconds") or 300,
            )
        raise ValueError("tool_unknown")


def datetime_now():
    from datetime import datetime

    return datetime.now().astimezone().isoformat(timespec="seconds")


def main():
    try:
        raw = sys.stdin.buffer.read()
        payload = (
            json.loads(raw.decode("utf-8"))
            if raw.strip()
            else {"action": "health"}
        )
        result = WslWorker().handle(payload)
    except Exception as exc:
        result = {
            "ok": False,
            "error": type(exc).__name__,
            "detail": str(exc)[:500],
        }
    sys.stdout.write(
        json.dumps(result, ensure_ascii=False, sort_keys=True)
    )
    sys.stdout.flush()


if __name__ == "__main__":
    main()


__all__ = ["WslWorker"]
