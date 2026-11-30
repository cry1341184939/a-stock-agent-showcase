from __future__ import annotations

import json
import os
import threading
from contextlib import contextmanager
from pathlib import Path

from harness.contracts import canonical_json


class SecurityStore:
    def __init__(self, root):
        self.root = Path(root) / "security"
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._lock_path = self.root / ".security.lock"

    def _path(self, category, item_id):
        path = self.root / category / (str(item_id) + ".json")
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def save(self, category, item_id, payload):
        path = self._path(category, item_id)
        temp = path.with_suffix(".json.tmp")
        with self._transaction():
            temp.write_text(canonical_json(payload), encoding="utf-8")
            os.replace(temp, path)
        return payload

    def load(self, category, item_id):
        path = self._path(category, item_id)
        with self._transaction():
            return json.loads(path.read_text(encoding="utf-8"))

    def list(self, category):
        directory = self.root / category
        if not directory.exists():
            return []
        with self._transaction():
            return [
                json.loads(path.read_text(encoding="utf-8"))
                for path in sorted(directory.glob("*.json"))
            ]

    def mutate(self, category, item_id, updater):
        path = self._path(category, item_id)
        with self._transaction():
            if path.exists():
                current = json.loads(path.read_text(encoding="utf-8"))
            else:
                current = None
            updated = updater(current)
            if not isinstance(updated, dict):
                raise ValueError("security_record_invalid")
            temp = path.with_suffix(".json.tmp")
            temp.write_text(canonical_json(updated), encoding="utf-8")
            os.replace(temp, path)
            return updated

    @contextmanager
    def _transaction(self):
        with self._lock:
            with self._lock_path.open("a+b") as handle:
                if handle.tell() == 0:
                    handle.write(b"\0")
                    handle.flush()
                handle.seek(0)
                locked = False
                try:
                    try:
                        import msvcrt

                        msvcrt.locking(
                            handle.fileno(),
                            msvcrt.LK_LOCK,
                            1,
                        )
                    except ImportError:
                        import fcntl

                        fcntl.flock(
                            handle.fileno(),
                            fcntl.LOCK_EX,
                        )
                    locked = True
                    yield
                finally:
                    if locked:
                        try:
                            import msvcrt

                            handle.seek(0)
                            msvcrt.locking(
                                handle.fileno(),
                                msvcrt.LK_UNLCK,
                                1,
                            )
                        except ImportError:
                            import fcntl

                            fcntl.flock(
                                handle.fileno(),
                                fcntl.LOCK_UN,
                            )


__all__ = ["SecurityStore"]
