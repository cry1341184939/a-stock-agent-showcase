from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime
from pathlib import Path


IGNORED_DIRS = frozenset({
    ".git",
    ".hg",
    ".svn",
    ".venv",
    "venv",
    "__pycache__",
    "node_modules",
    "dist",
    "build",
    "target",
    "vendor",
    ".next",
    ".cache",
})
IGNORED_FILES = frozenset({
    ".env",
    ".npmrc",
    ".pypirc",
    "secrets.json",
    "credentials.json",
    "id_rsa",
})
IGNORED_SUFFIXES = (
    ".pem",
    ".key",
    ".pfx",
    ".p12",
    ".crt",
)
LANGUAGE_BY_SUFFIX = {
    ".py": "python",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".go": "go",
    ".rs": "rust",
    ".java": "java",
    ".cs": "csharp",
    ".cpp": "cpp",
    ".c": "c",
    ".html": "html",
    ".css": "css",
    ".sql": "sql",
    ".sh": "shell",
    ".ps1": "powershell",
}
KEY_FILE_NAMES = frozenset({
    "README.md",
    "AGENTS.md",
    "package.json",
    "pnpm-lock.yaml",
    "package-lock.json",
    "yarn.lock",
    "pyproject.toml",
    "requirements.txt",
    "Pipfile",
    "poetry.lock",
    "Cargo.toml",
    "go.mod",
})


def _sensitive_path(relative):
    name = relative.name.casefold()
    return (
        name in {item.casefold() for item in IGNORED_FILES}
        or name.startswith(".env.")
        or any(name.endswith(suffix) for suffix in IGNORED_SUFFIXES)
    )


class RepositoryScanner:
    def __init__(self, *, max_files=5000, max_manifest_bytes=256 * 1024):
        self.max_files = max(1, min(int(max_files or 5000), 50000))
        self.max_manifest_bytes = max(
            1024,
            min(int(max_manifest_bytes or 262144), 2 * 1024 * 1024),
        )

    def scan(self, repo_path):
        root = Path(repo_path).expanduser().resolve()
        if not root.is_dir():
            raise ValueError("repo_not_directory")
        languages = set()
        manifests = []
        key_files = []
        relative_paths = []
        python_tests = False
        package_json = None
        truncated = False
        file_count = 0
        for current, dirnames, filenames in os.walk(
            root,
            topdown=True,
            followlinks=False,
        ):
            dirnames[:] = sorted(
                name for name in dirnames
                if name not in IGNORED_DIRS
                and not (Path(current) / name).is_symlink()
            )
            for filename in sorted(filenames):
                path = Path(current) / filename
                if path.is_symlink():
                    continue
                try:
                    relative = path.relative_to(root)
                except ValueError:
                    continue
                if _sensitive_path(relative):
                    continue
                if file_count >= self.max_files:
                    truncated = True
                    break
                file_count += 1
                relative_text = relative.as_posix()
                relative_paths.append(relative_text)
                suffix = path.suffix.casefold()
                language = LANGUAGE_BY_SUFFIX.get(suffix)
                if language:
                    languages.add(language)
                if filename.casefold().startswith("test_") and suffix == ".py":
                    python_tests = True
                if filename in KEY_FILE_NAMES:
                    if len(key_files) < 30:
                        key_files.append(relative_text)
                    if filename in {
                        "package.json",
                        "requirements.txt",
                        "pyproject.toml",
                        "Pipfile",
                        "Cargo.toml",
                        "go.mod",
                    } and relative_text not in manifests:
                        manifests.append(relative_text)
                if filename == "package.json" and package_json is None:
                    package_json = self._read_package_json(path)
            if truncated:
                break
        commands = self._test_candidates(
            root=root,
            package_json=package_json,
            python_tests=python_tests,
        )
        fingerprint = hashlib.sha256(
            "\n".join(sorted(relative_paths)).encode("utf-8")
        ).hexdigest()
        return {
            "ok": True,
            "repo_name": root.name,
            "repo_fingerprint": fingerprint,
            "languages": sorted(languages),
            "manifests": sorted(manifests),
            "key_files": key_files,
            "test_candidates": commands,
            "file_count": file_count,
            "truncated": truncated,
            "warnings": (
                ["scan_file_limit_reached"] if truncated else []
            ),
            "scanned_at": datetime.now().astimezone().isoformat(
                timespec="seconds"
            ),
        }

    def _read_package_json(self, path):
        try:
            if path.stat().st_size > self.max_manifest_bytes:
                return {}
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return {}
        return payload if isinstance(payload, dict) else {}

    def _test_candidates(self, *, root, package_json, python_tests):
        result = []
        scripts = (
            package_json.get("scripts")
            if isinstance(package_json, dict)
            else None
        )
        scripts = scripts if isinstance(scripts, dict) else {}
        if "test" in scripts:
            manager = (
                "pnpm"
                if (root / "pnpm-lock.yaml").is_file()
                else "npm"
            )
            result.append({
                "command_id": "node_test",
                "argv": [manager, "test"],
                "expected_exit_codes": [0],
                "source": "package.json",
            })
        if "lint" in scripts:
            manager = (
                "pnpm"
                if (root / "pnpm-lock.yaml").is_file()
                else "npm"
            )
            result.append({
                "command_id": "node_lint",
                "argv": [manager, "lint"],
                "expected_exit_codes": [0],
                "source": "package.json",
            })
        if python_tests and (root / "tests").is_dir():
            result.append({
                "command_id": "python_unittest",
                "argv": [
                    "python",
                    "-m",
                    "unittest",
                    "discover",
                    "-s",
                    "tests",
                    "-p",
                    "test_*.py",
                ],
                "expected_exit_codes": [0],
                "source": "tests_directory",
            })
        return result


__all__ = ["RepositoryScanner"]
