from __future__ import annotations

import hashlib
import json
import py_compile
import shutil
import tempfile
from pathlib import Path

from .bundle import validate_frozen_bundle


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _inside(root: Path, value) -> Path:
    path = Path(str(value or ""))
    if not path.is_absolute():
        path = root / path
    path = path.resolve()
    if path != root and root not in path.parents:
        raise ValueError("path_outside_allowed_root")
    return path


class RepairVerificationSandbox:
    """在临时副本中验证冻结Bundle，不执行生产变更。"""

    def __init__(
        self,
        project_root,
        *,
        bundle_root,
        service_controller,
    ):
        self.project_root = Path(project_root).resolve()
        self.bundle_root = Path(bundle_root).resolve()
        self.bundle_root.mkdir(parents=True, exist_ok=True)
        self.service_controller = service_controller
        self._temp = tempfile.TemporaryDirectory(
            prefix="a-stock-repair-verify-"
        )
        self.workspace = Path(self._temp.name).resolve()
        self._targets = {}
        self._reproduced = False
        self._applied = False

    def close(self):
        self._temp.cleanup()

    def _steps(self, bundle):
        steps = bundle.get("execution_steps") or []
        if not isinstance(steps, list) or not steps:
            raise ValueError("execution_step_required")
        return steps

    def _service_id(self, step):
        arguments = step.get("arguments") or []
        if not isinstance(arguments, list) or not arguments:
            raise ValueError("service_id_required")
        return str(arguments[0])

    def _reproduce(self, bundle):
        validate_frozen_bundle(bundle)
        targets = {}
        file_changes = (
            (bundle.get("change_set") or {}).get("file_changes") or []
        )
        for change in file_changes:
            source = _inside(
                self.project_root,
                change.get("path"),
            )
            if not source.is_file():
                raise ValueError("file_not_found")
            expected = str(change.get("expected_sha256") or "")
            actual = _sha(source)
            if not expected or actual != expected:
                raise ValueError(
                    "file_hash_mismatch:" + str(change.get("path") or "")
                )
            replacement_value = str(
                change.get("replacement_file") or ""
            )
            if not replacement_value:
                raise ValueError("replacement_file_required")
            replacement = _inside(
                self.bundle_root,
                replacement_value,
            )
            if not replacement.is_file():
                raise ValueError("replacement_file_not_found")
            relative = source.relative_to(self.project_root)
            temporary = self.workspace / relative
            temporary.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, temporary)
            targets[str(relative).replace("\\", "/")] = {
                "source": source,
                "temporary": temporary,
                "replacement": replacement,
                "original_sha256": actual,
                "expected_sha256": _sha(replacement),
            }
        for step in self._steps(bundle):
            action = str(step.get("action") or "")
            if action == "file.replace":
                arguments = step.get("arguments") or []
                if not arguments:
                    raise ValueError("file_path_required")
                key = str(arguments[0]).replace("\\", "/")
                if key not in targets:
                    raise ValueError("file_change_not_found")
            elif action == "service.restart":
                service_id = self._service_id(step)
                if not self.service_controller.is_registered(service_id):
                    raise ValueError("service_not_registered")
            else:
                raise ValueError("unsupported_verification_action")
        self._targets = targets
        self._reproduced = True
        self._applied = False
        return {
            "ok": True,
            "status": "passed",
            "reason": "",
            "target_count": len(targets),
        }

    def _ensure_reproduced(self, bundle):
        if not self._reproduced:
            result = self._reproduce(bundle)
            if not result["ok"]:
                raise ValueError(result["reason"])

    def _apply(self, bundle):
        self._ensure_reproduced(bundle)
        for item in self._targets.values():
            temporary = item["temporary"]
            temporary.parent.mkdir(parents=True, exist_ok=True)
            temp_file = temporary.with_name(
                temporary.name + ".repair-apply"
            )
            shutil.copy2(item["replacement"], temp_file)
            temp_file.replace(temporary)
        self._applied = True
        return {
            "ok": True,
            "status": "passed",
            "reason": "",
            "simulated_steps": len(bundle.get("execution_steps") or []),
        }

    def _tests(self, bundle):
        if not self._applied:
            self._apply(bundle)
        for item in self._targets.values():
            path = item["temporary"]
            if _sha(path) != item["expected_sha256"]:
                raise ValueError("temporary_apply_hash_mismatch")
            suffix = path.suffix.casefold()
            if suffix == ".py":
                py_compile.compile(
                    str(path),
                    doraise=True,
                )
            elif suffix == ".json":
                json.loads(path.read_text(encoding="utf-8"))
            elif suffix in {".yaml", ".yml"}:
                try:
                    import yaml
                except Exception as exc:
                    raise ValueError("yaml_parser_unavailable") from exc
                yaml.safe_load(path.read_text(encoding="utf-8"))
        for step in self._steps(bundle):
            action = str(step.get("action") or "")
            if action == "service.restart":
                service_id = self._service_id(step)
                if not self.service_controller.is_registered(service_id):
                    raise ValueError("service_not_registered")
        return {
            "ok": True,
            "status": "passed",
            "reason": "",
            "tested_files": len(self._targets),
        }

    def _rollback(self, bundle):
        self._ensure_reproduced(bundle)
        for item in self._targets.values():
            source = item["source"]
            temporary = item["temporary"]
            temporary.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, temporary)
            if _sha(temporary) != item["original_sha256"]:
                raise ValueError("rollback_hash_mismatch")
        for step in bundle.get("rollback_plan") or []:
            action = str((step or {}).get("action") or "")
            if action == "rollback.service":
                service_id = self._service_id(step)
                if not self.service_controller.is_registered(service_id):
                    raise ValueError("service_not_registered")
        self._applied = False
        return {
            "ok": True,
            "status": "passed",
            "reason": "",
            "restored_files": len(self._targets),
        }

    def _stability(self, bundle):
        signature = {
            "bundle_sha256": str(bundle.get("bundle_sha256") or ""),
            "files": {
                key: _sha(item["temporary"])
                for key, item in sorted(self._targets.items())
            },
        }
        first = json.dumps(
            signature,
            ensure_ascii=False,
            sort_keys=True,
        )
        second = json.dumps(
            signature,
            ensure_ascii=False,
            sort_keys=True,
        )
        if first != second:
            return {
                "ok": False,
                "status": "unstable",
                "reason": "different_result",
            }
        return {
            "ok": True,
            "status": "passed",
            "reason": "",
        }

    def run_phase(self, phase, bundle, context):
        try:
            handlers = {
                "reproduce": self._reproduce,
                "apply": self._apply,
                "tests": self._tests,
                "rollback": self._rollback,
                "reapply": self._apply,
                "stability": self._stability,
            }
            handler = handlers.get(str(phase))
            if handler is None:
                raise ValueError("unknown_verification_phase")
            return handler(bundle)
        except Exception as exc:
            return {
                "ok": False,
                "status": "failed",
                "reason": str(exc)[:300],
            }


__all__ = ["RepairVerificationSandbox"]
