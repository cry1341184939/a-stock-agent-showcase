from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path

from harness.contracts import stable_hash

from .governance_scopes import require_governance_scope


def _parse_time(value):
    if not value:
        return None
    parsed = datetime.fromisoformat(str(value))
    if parsed.tzinfo is None:
        parsed = parsed.astimezone()
    return parsed


def load_manifest(
    db_path,
    now=None,
    scopes=(),
    require_l3_expiry=True,
):
    now_value = (
        datetime.fromisoformat(now)
        if isinstance(now, str)
        else now or datetime.now().astimezone()
    )
    if now_value.tzinfo is None:
        now_value = now_value.astimezone()
    selected_scopes = tuple(sorted({
        require_governance_scope(scope)
        for scope in (scopes or ())
    }))
    uri = Path(db_path).resolve().as_uri() + "?mode=ro"
    connection = sqlite3.connect(uri, uri=True)
    connection.row_factory = sqlite3.Row
    try:
        rules = []
        for row in connection.execute(
            """
            SELECT r.rule_key, r.title, r.enforcement, r.priority,
                   v.level, v.scope, v.version, v.content_sha256
            FROM rule_versions v
            JOIN rules r ON r.rule_version_id=v.id
            WHERE v.status='active'
            ORDER BY v.level, v.scope, r.rule_key
            """
        ):
            if (
                selected_scopes
                and row["level"] != "L1"
                and row["scope"] not in selected_scopes
            ):
                continue
            rules.append({
                "rule_key": row["rule_key"],
                "title": row["title"],
                "level": row["level"],
                "scope": row["scope"],
                "version": row["version"],
                "enforcement": row["enforcement"],
                "priority": int(row["priority"] or 0),
                "content_sha256": row["content_sha256"],
            })
        memos = []
        for row in connection.execute(
            """
            SELECT memo_id, role_id, title, expires_at, content
            FROM memos WHERE status='active'
            ORDER BY role_id, memo_id
            """
        ):
            if (
                selected_scopes
                and row["role_id"] not in selected_scopes
            ):
                continue
            if require_l3_expiry and not row["expires_at"]:
                continue
            expires_at = _parse_time(row["expires_at"])
            if expires_at is not None and expires_at <= now_value:
                continue
            memos.append({
                "memo_id": row["memo_id"],
                "role_id": row["role_id"],
                "title": row["title"],
                "expires_at": row["expires_at"],
                "content_sha256": stable_hash(row["content"] or ""),
            })
    finally:
        connection.close()
    payload = {
        "scopes": list(selected_scopes),
        "rules": rules,
        "memos": memos,
    }
    return {
        **payload,
        "generated_at": now_value.isoformat(timespec="seconds"),
        "manifest_hash": stable_hash(payload),
    }


__all__ = ["load_manifest"]
