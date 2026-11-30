from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import re
import shutil
import tarfile
import uuid
from datetime import datetime
from pathlib import Path

from harness.contracts import stable_hash


IGNORED_DIR_NAMES = frozenset({
    ".codex",
    ".git",
    ".hg",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".svn",
    ".venv",
    ".protocol-runtime",
    "__pycache__",
    "backups",
    "cache",
    "data",
    "dist",
    "logs",
    "node_modules",
    "output",
    "repair_runs",
    "venv",
    "media",
    "inbox",
})
IGNORED_FILE_SUFFIXES = (
    ".7z",
    ".bmp",
    ".db",
    ".db-shm",
    ".db-wal",
    ".gif",
    ".gz",
    ".ico",
    ".jpeg",
    ".jpg",
    ".key",
    ".log",
    ".p12",
    ".pem",
    ".pfx",
    ".png",
    ".pyc",
    ".tar",
    ".webp",
    ".zip",
)
IGNORED_FILE_NAMES = frozenset({
    ".env",
    ".npmrc",
    ".pypirc",
    "credentials.json",
    "secrets.json",
})
CONFIG_SUFFIXES = frozenset({
    ".cfg",
    ".conf",
    ".ini",
    ".json",
    ".toml",
    ".yaml",
    ".yml",
})
STRONG_SECRET_PATTERNS = (
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{24,}\b"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{20,}\b"),
)
CONFIG_SECRET_RE = re.compile(
    r"(?im)^\s*[\"']?"
    r"(?:api[_-]?key|apikey|token|secret|password|private[_-]?key|"
    r"access[_-]?key|client[_-]?secret)"
    r"[\"']?\s*[:=]\s*[\"']?([^\"'\s#]{12,})"
)
SECRET_PLACEHOLDER_MARKERS = (
    "${",
    "$(",
    "<",
    "changeme",
    "dummy",
    "example",
    "fake",
    "placeholder",
    "process.env",
    "test",
    "your_",
)


def _sha256_bytes(value):
    return hashlib.sha256(value).hexdigest()


def _is_ignored_file(path, relative):
    name = path.name.casefold()
    lowered = relative.as_posix().casefold()
    if name in IGNORED_FILE_NAMES or name.startswith(".env."):
        return True
    if any(lowered.endswith(suffix) for suffix in IGNORED_FILE_SUFFIXES):
        return True
    if "node_modules/" in lowered:
        return True
    if "/__pycache__/" in "/" + lowered:
        return True
    if lowered.startswith("research/media/"):
        return True
    if lowered.startswith("research/cache/"):
        return True
    if lowered.startswith("research/inbox/"):
        return True
    return False


def _safe_text_file(path, max_bytes):
    size = path.stat().st_size
    if size > max_bytes:
        return None, None
    data = path.read_bytes()
    if b"\x00" in data:
        return None, None
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None, None
    return data, text


def _contains_sensitive_text(relative, text):
    if any(pattern.search(text) for pattern in STRONG_SECRET_PATTERNS):
        return True
    if relative.suffix.casefold() not in CONFIG_SUFFIXES:
        return False
    for match in CONFIG_SECRET_RE.finditer(text):
        value = match.group(1).strip().casefold()
        if not value:
            continue
        if any(marker in value for marker in SECRET_PLACEHOLDER_MARKERS):
            continue
        return True
    return False


class SourceSnapshotBuilder:
    def __init__(
        self,
        project_root,
        output_root,
        *,
        max_file_bytes=2 * 1024 * 1024,
        max_total_bytes=64 * 1024 * 1024,
        max_files=50000,
    ):
        self.project_root = Path(project_root).expanduser().resolve()
        self.output_root = Path(output_root).expanduser().resolve()
        self.max_file_bytes = max(
            1,
            min(int(max_file_bytes or 2 * 1024 * 1024), 16 * 1024 * 1024),
        )
        self.max_total_bytes = max(
            1,
            min(
                int(max_total_bytes or 64 * 1024 * 1024),
                512 * 1024 * 1024,
            ),
        )
        self.max_files = max(1, min(int(max_files or 50000), 200000))

    def _collect(self):
        if not self.project_root.is_dir():
            raise ValueError("snapshot_project_root_missing")
        files = []
        excluded_sensitive = []
        total_bytes = 0
        for current, dirnames, filenames in os.walk(
            self.project_root,
            topdown=True,
            followlinks=False,
        ):
            current_path = Path(current)
            kept_dirs = []
            for name in sorted(dirnames):
                path = current_path / name
                if path.is_symlink():
                    raise ValueError("snapshot_symlink_forbidden")
                if name.casefold() in IGNORED_DIR_NAMES:
                    continue
                rel = path.relative_to(self.project_root)
                if str(rel).replace("\\", "/").casefold().startswith(
                    ("research/media", "research/cache", "research/inbox")
                ):
                    continue
                kept_dirs.append(name)
            dirnames[:] = kept_dirs
            for name in sorted(filenames):
                path = current_path / name
                if path.is_symlink():
                    raise ValueError("snapshot_symlink_forbidden")
                relative = path.relative_to(self.project_root)
                if _is_ignored_file(path, relative):
                    continue
                data, text = _safe_text_file(
                    path,
                    self.max_file_bytes,
                )
                if data is None:
                    continue
                if _contains_sensitive_text(relative, text):
                    excluded_sensitive.append(relative.as_posix())
                    continue
                total_bytes += len(data)
                if total_bytes > self.max_total_bytes:
                    raise ValueError("snapshot_total_size_exceeded")
                if len(files) >= self.max_files:
                    raise ValueError("snapshot_file_limit_exceeded")
                files.append({
                    "path": relative.as_posix(),
                    "sha256": _sha256_bytes(data),
                    "bytes": len(data),
                    "text": text,
                })
        files.sort(key=lambda item: item["path"])
        return files, excluded_sensitive

    def _build_archive(self, files, archive_path):
        raw = io.BytesIO()
        gzip_buffer = io.BytesIO()
        with gzip.GzipFile(
            filename="",
            mode="wb",
            fileobj=gzip_buffer,
            mtime=0,
        ) as compressed:
            with tarfile.open(
                fileobj=compressed,
                mode="w",
                format=tarfile.PAX_FORMAT,
            ) as archive:
                for item in files:
                    data = item["text"].encode("utf-8")
                    info = tarfile.TarInfo("repo/" + item["path"])
                    info.size = len(data)
                    info.mtime = 0
                    info.uid = 0
                    info.gid = 0
                    info.uname = ""
                    info.gname = ""
                    info.mode = 0o644
                    archive.addfile(info, io.BytesIO(data))
        raw.write(gzip_buffer.getvalue())
        payload = raw.getvalue()
        archive_path.parent.mkdir(parents=True, exist_ok=True)
        temp = archive_path.with_name(
            archive_path.name + "." + uuid.uuid4().hex + ".tmp"
        )
        temp.write_bytes(payload)
        os.replace(temp, archive_path)
        return _sha256_bytes(payload)

    def build(self, mission_id):
        mission_id = str(mission_id or "").strip()
        if not mission_id:
            raise ValueError("snapshot_mission_id_required")
        files, excluded_sensitive = self._collect()
        public_files = [
            {
                "path": item["path"],
                "sha256": item["sha256"],
                "bytes": item["bytes"],
            }
            for item in files
        ]
        manifest_base = {
            "schema_version": 1,
            "project_root": str(self.project_root),
            "file_count": len(public_files),
            "total_bytes": sum(item["bytes"] for item in public_files),
            "files": public_files,
            "excluded_sensitive_count": len(excluded_sensitive),
            "created_at": datetime.now().astimezone().isoformat(
                timespec="seconds"
            ),
        }
        mission_dir = self.output_root / mission_id
        mission_dir.mkdir(parents=True, exist_ok=True)
        archive_path = mission_dir / "source.tar.gz"
        archive_sha256 = self._build_archive(files, archive_path)
        manifest_hash = stable_hash({
            "files": public_files,
            "file_count": manifest_base["file_count"],
            "total_bytes": manifest_base["total_bytes"],
            "excluded_sensitive_count": len(excluded_sensitive),
        })
        manifest = {
            **manifest_base,
            "manifest_hash": manifest_hash,
            "archive_path": str(archive_path),
            "archive_sha256": archive_sha256,
        }
        manifest_path = mission_dir / "manifest.json"
        temp = manifest_path.with_name(
            manifest_path.name + "." + uuid.uuid4().hex + ".tmp"
        )
        temp.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(temp, manifest_path)
        return {
            "ok": True,
            "mission_id": mission_id,
            "archive_path": str(archive_path),
            "archive_sha256": archive_sha256,
            "manifest_path": str(manifest_path),
            "manifest_hash": manifest_hash,
            "file_count": manifest_base["file_count"],
            "total_bytes": manifest_base["total_bytes"],
            "files": public_files,
            "excluded_sensitive_count": len(excluded_sensitive),
        }

    def cleanup(self, mission_id):
        mission_dir = (
            self.output_root / str(mission_id or "")
        ).resolve()
        if self.output_root not in mission_dir.parents:
            raise ValueError("snapshot_cleanup_path_escape")
        if mission_dir.exists():
            shutil.rmtree(mission_dir)
        return {"ok": True, "removed": not mission_dir.exists()}


__all__ = ["SourceSnapshotBuilder"]
