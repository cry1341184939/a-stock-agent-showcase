from __future__ import annotations

import json
import uuid
from contextlib import closing
from datetime import datetime, timedelta, timezone

from .contracts import (
    MAX_CONTENT_CHARS,
    MemoryError,
    canonical_json,
    normalize_scope,
    normalize_source_refs,
    normalize_time,
    normalize_trust,
    stable_hash,
    stable_id,
    utc_now,
)
from .redaction import redact_memory_text
from .store import MemoryStore


READ_COMMANDS = frozenset({
    "memory_get_context",
    "memory_search",
    "memory_recover_session",
    "memory_get_episode",
    "memory_get_graph_neighborhood",
    "memory_health",
    "memory_get_metrics",
})
WRITE_COMMANDS = frozenset({
    "memory_write_episode",
    "memory_update_working_state",
    "memory_upsert_structured_candidate",
    "memory_link",
    "memory_promote_candidate",
    "memory_request_forget",
})
ALL_COMMANDS = READ_COMMANDS | WRITE_COMMANDS


class MemoryService:
    def __init__(
        self,
        db_path,
        *,
        action_ttl_seconds=900,
        clock=None,
    ):
        self.store = (
            db_path
            if isinstance(db_path, MemoryStore)
            else MemoryStore(db_path)
        )
        self.action_ttl_seconds = max(
            30,
            min(int(action_ttl_seconds or 900), 86400),
        )
        self.clock = clock or (
            lambda: datetime.now(timezone.utc)
        )

    def _now_dt(self):
        value = self.clock()
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)

    def _now(self):
        return self._now_dt().isoformat(timespec="seconds")

    @staticmethod
    def _scope_payload(payload):
        return normalize_scope(payload.get("scope"))

    def dispatch(self, command, payload=None):
        command = str(command or "").strip()
        if command not in ALL_COMMANDS:
            return {
                "ok": False,
                "error": {
                    "code": "memory_command_forbidden",
                    "message": "记忆命令未登记",
                },
            }
        payload = dict(payload or {})
        handlers = {
            "memory_get_context": self.get_context,
            "memory_search": self.search,
            "memory_recover_session": self.recover_session,
            "memory_get_episode": self.get_episode,
            "memory_get_graph_neighborhood": self.graph_neighborhood,
            "memory_health": self.health,
            "memory_get_metrics": self.metrics,
            "memory_write_episode": self.write_episode,
            "memory_update_working_state": self.update_working_state,
            "memory_upsert_structured_candidate": (
                self.upsert_structured_candidate
            ),
            "memory_link": self.link,
            "memory_promote_candidate": self.promote_candidate,
            "memory_request_forget": self.request_forget,
        }
        try:
            data = handlers[command](payload)
        except MemoryError as exc:
            return {
                "ok": False,
                "error": {
                    "code": exc.code,
                    "message": exc.message,
                    "details": exc.details,
                },
            }
        except (TypeError, ValueError) as exc:
            return {
                "ok": False,
                "error": {
                    "code": str(exc) or "memory_input_invalid",
                    "message": "记忆输入校验失败",
                },
            }
        return {
            "ok": True,
            "command": command,
            "data": data,
        }

    def health(self, payload=None):
        return self.store.health()

    def metrics(self, payload=None):
        return self.store.metrics()

    def search(self, payload):
        return self.store.search(
            scope=payload.get("scope"),
            scopes=payload.get("scopes"),
            query=payload.get("query") or "",
            limit=payload.get("limit") or 10,
            trust_levels=payload.get("trust_levels") or (),
            since=payload.get("since") or "",
            until=payload.get("until") or "",
        )

    def recover_session(self, payload):
        return self.store.recover_session(
            scope=self._scope_payload(payload),
            session_id=payload.get("session_id") or "",
            conversation_id=payload.get("conversation_id") or "",
            limit=payload.get("limit") or 10,
        )

    def get_episode(self, payload):
        scope = self._scope_payload(payload)
        episode = self.store.get_episode(payload.get("episode_id"))
        if episode["scope"] != scope:
            raise MemoryError(
                "episode_not_found",
                "情景记录不存在",
            )
        return episode

    def graph_neighborhood(self, payload):
        return self.store.graph_neighborhood(
            scope=self._scope_payload(payload),
            entity_id=payload.get("entity_id") or "",
            entity_name=payload.get("entity_name") or "",
            max_hops=payload.get("max_hops") or 2,
            max_nodes=payload.get("max_nodes") or 20,
            max_edges=payload.get("max_edges") or 30,
        )

    def write_episode(self, payload):
        return self.store.write_episode(
            scope=self._scope_payload(payload),
            session_id=payload.get("session_id"),
            conversation_id=payload.get("conversation_id") or "",
            task_id=payload.get("task_id") or "",
            run_id=payload.get("run_id") or "",
            kind=payload.get("kind"),
            role=payload.get("role") or "",
            summary=payload.get("summary") or "",
            content=payload.get("content") or "",
            event_at=payload.get("event_at") or "",
            observed_at=payload.get("observed_at") or "",
            trust_level=payload.get("trust_level")
            or "system_derived",
            sensitivity=payload.get("sensitivity") or "normal",
            source_refs=payload.get("source_refs") or [],
            metadata=payload.get("metadata") or {},
            idempotency_key=payload.get("idempotency_key"),
        )

    def update_working_state(self, payload):
        return self.store.update_working_state(
            scope=self._scope_payload(payload),
            session_id=payload.get("session_id"),
            conversation_id=payload.get("conversation_id") or "",
            task_id=payload.get("task_id") or "",
            run_id=payload.get("run_id") or "",
            status=payload.get("status"),
            checkpoint=payload.get("checkpoint") or {},
            pending_action=payload.get("pending_action") or {},
            expected_version=payload.get("expected_version"),
        )

    def upsert_structured_candidate(self, payload):
        return self.store.upsert_structured_candidate(
            scope=self._scope_payload(payload),
            subject_name=payload.get("subject_name"),
            subject_type=payload.get("subject_type") or "topic",
            predicate=payload.get("predicate"),
            object_value=payload.get("object_value"),
            object_type=payload.get("object_type") or "",
            object_entity_name=(
                payload.get("object_entity_name") or ""
            ),
            source_refs=payload.get("source_refs") or [],
            confidence=payload.get("confidence") or 0.5,
            trust_level=payload.get("trust_level")
            or "model_generated",
            source_episode_id=payload.get("source_episode_id") or "",
            valid_from=payload.get("valid_from") or "",
            valid_until=payload.get("valid_until") or "",
        )

    def link(self, payload):
        return self.store.link_entities(
            scope=self._scope_payload(payload),
            from_entity_id=payload.get("from_entity_id"),
            relation_type=payload.get("relation_type"),
            to_entity_id=payload.get("to_entity_id"),
            source_refs=payload.get("source_refs") or [],
            trust_level=payload.get("trust_level")
            or "model_generated",
            confidence=payload.get("confidence") or 0.5,
        )

    def _fact(self, *, scope, fact_id):
        with self.store._lock, closing(
            self.store._connect()
        ) as connection:
            row = connection.execute(
                "SELECT * FROM facts WHERE scope=? AND fact_id=?",
                (scope, str(fact_id or "")),
            ).fetchone()
        if row is None:
            raise MemoryError(
                "fact_not_found",
                "结构化事实不存在",
            )
        return self.store._fact_from_row(row)

    def promote_candidate(self, payload):
        scope = self._scope_payload(payload)
        fact = self._fact(
            scope=scope,
            fact_id=payload.get("fact_id"),
        )
        if fact["status"] != "candidate":
            raise MemoryError(
                "candidate_not_pending",
                "只有候选事实可以申请激活",
                {"status": fact["status"]},
            )
        now = self._now_dt()
        action_id = "act_" + uuid.uuid4().hex
        confirmation_phrase = f"确认 #{action_id}"
        expires_at = (
            now + timedelta(seconds=self.action_ttl_seconds)
        ).isoformat(timespec="seconds")
        payload_hash = stable_hash({
            "scope": scope,
            "action_type": "promote_fact",
            "fact_id": fact["fact_id"],
            "status": fact["status"],
        })
        with self.store._lock, closing(
            self.store._connect()
        ) as connection:
            connection.execute(
                "INSERT INTO memory_actions("
                "action_id,scope,action_type,payload_hash,payload_json,"
                "target_id,"
                "confirmation_phrase,expires_at,consumed_at,"
                "created_at,status"
                ") VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (
                    action_id,
                    scope,
                    "promote_fact",
                    payload_hash,
                    "{}",
                    fact["fact_id"],
                    confirmation_phrase,
                    expires_at,
                    None,
                    now.isoformat(timespec="seconds"),
                    "pending",
                ),
            )
            self.store._record_event(
                connection,
                scope=scope,
                kind="candidate.promote.preview",
                status="requested",
                details={
                    "action_id": action_id,
                    "fact_id": fact["fact_id"],
                },
            )
            connection.commit()
        return {
            "status": "awaiting_confirmation",
            "activated": False,
            "action_id": action_id,
            "confirmation_phrase": confirmation_phrase,
            "expires_at": expires_at,
            "fact": fact,
        }

    def confirm_action(self, action_id, confirmation_phrase):
        action_id = str(action_id or "").strip()
        confirmation_phrase = str(confirmation_phrase or "").strip()
        with self.store._lock, closing(
            self.store._connect()
        ) as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                action = connection.execute(
                    "SELECT * FROM memory_actions WHERE action_id=?",
                    (action_id,),
                ).fetchone()
                if action is None:
                    raise MemoryError(
                        "action_not_found",
                        "确认动作不存在",
                    )
                if (
                    action["consumed_at"]
                    or action["status"] == "consumed"
                ):
                    raise MemoryError(
                        "action_consumed",
                        "确认动作已消费",
                    )
                now = self._now()
                if action["status"] == "expired" or now > action["expires_at"]:
                    connection.execute(
                        "UPDATE memory_actions SET status='expired' "
                        "WHERE action_id=?",
                        (action_id,),
                    )
                    connection.commit()
                    raise MemoryError(
                        "action_expired",
                        "确认动作已过期",
                    )
                if confirmation_phrase != action["confirmation_phrase"]:
                    raise MemoryError(
                        "confirmation_mismatch",
                        "确认短语不匹配",
                    )
                fact = connection.execute(
                    "SELECT * FROM facts WHERE scope=? AND fact_id=?",
                    (
                        action["scope"],
                        action["target_id"],
                    ),
                ).fetchone()
                if fact is None:
                    raise MemoryError(
                        "fact_not_found",
                        "结构化事实不存在",
                    )
                if fact["status"] != "candidate":
                    raise MemoryError(
                        "candidate_not_pending",
                        "候选事实状态已变化",
                        {"status": fact["status"]},
                    )
                connection.execute(
                    "UPDATE facts SET status='active',activated_at=? "
                    "WHERE scope=? AND fact_id=?",
                    (now, action["scope"], action["target_id"]),
                )
                connection.execute(
                    "UPDATE memory_actions SET status='consumed',"
                    "consumed_at=? WHERE action_id=?",
                    (now, action_id),
                )
                self.store._record_event(
                    connection,
                    scope=action["scope"],
                    kind="candidate.promote.confirmed",
                    status="succeeded",
                    details={
                        "action_id": action_id,
                        "fact_id": action["target_id"],
                    },
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return {
            "ok": True,
            "action_id": action_id,
            "fact_id": action["target_id"],
            "status": "active",
            "activated_at": now,
            "confirmation_consumed": True,
        }

    def preview_migration(self, payload):
        scope = self._scope_payload(payload)
        conversations = payload.get("conversations") or []
        if not isinstance(conversations, list):
            raise MemoryError(
                "migration_conversations_invalid",
                "旧会话列表格式非法",
            )
        if len(conversations) > 40:
            raise MemoryError(
                "migration_too_many_conversations",
                "单次最多迁移40个旧会话",
            )
        sanitized_episodes = []
        preview_items = []
        conversation_count = 0
        message_count = 0
        redacted_message_count = 0
        total_chars = 0
        seen_keys = set()
        for conversation in conversations:
            if not isinstance(conversation, dict):
                continue
            conversation_id = str(
                conversation.get("id") or ""
            ).strip()
            messages = conversation.get("messages") or []
            if not conversation_id or not isinstance(messages, list):
                continue
            conversation_count += 1
            for message in messages:
                if not isinstance(message, dict):
                    continue
                role = str(message.get("role") or "").strip()
                if role not in {"user", "assistant"}:
                    continue
                raw_content = str(message.get("content") or "")
                if not raw_content.strip():
                    continue
                if len(raw_content) > MAX_CONTENT_CHARS:
                    raise MemoryError(
                        "migration_message_too_large",
                        "单条旧消息超过大小限制",
                    )
                message_id = str(
                    message.get("id") or ""
                ).strip() or stable_hash({
                    "conversation_id": conversation_id,
                    "created_at": message.get("createdAt") or "",
                    "role": role,
                    "content": raw_content,
                })[:20]
                cleaned_content, redacted = redact_memory_text(
                    raw_content
                )
                cleaned_summary, summary_redacted = redact_memory_text(
                    raw_content[:500]
                )
                idempotency_key = (
                    f"migration:{conversation_id}:{message_id}"
                )
                if idempotency_key in seen_keys:
                    continue
                seen_keys.add(idempotency_key)
                sanitized_episodes.append({
                    "scope": scope,
                    "session_id": conversation_id,
                    "conversation_id": conversation_id,
                    "task_id": "",
                    "run_id": "",
                    "kind": "message",
                    "role": role,
                    "summary": cleaned_summary,
                    "content": cleaned_content,
                    "event_at": normalize_time(
                        message.get("createdAt"),
                        default=utc_now(),
                    ),
                    "trust_level": (
                        "user_provided"
                        if role == "user"
                        else "model_generated"
                    ),
                    "source_refs": normalize_source_refs([
                        f"conversation:{conversation_id}",
                        f"message:{message_id}",
                        "source:browser_local_storage",
                    ]),
                    "idempotency_key": idempotency_key,
                    "redacted": bool(
                        redacted or summary_redacted
                    ),
                })
                message_count += 1
                total_chars += len(cleaned_content)
                if redacted or summary_redacted:
                    redacted_message_count += 1
                if len(preview_items) < 5:
                    preview_items.append({
                        "conversation_id": conversation_id,
                        "message_id": message_id,
                        "role": role,
                        "content": cleaned_content[:160],
                        "redacted": bool(redacted or summary_redacted),
                    })
        if not sanitized_episodes:
            raise MemoryError(
                "migration_empty",
                "没有可迁移的旧会话消息",
            )
        if len(sanitized_episodes) > 2000 or total_chars > 2 * 1024 * 1024:
            raise MemoryError(
                "migration_budget_exceeded",
                "旧会话超过单次迁移预算",
            )
        with self.store._lock, closing(
            self.store._connect()
        ) as connection:
            existing_keys = set()
            keys = [
                item["idempotency_key"]
                for item in sanitized_episodes
            ]
            for start in range(0, len(keys), 200):
                batch = keys[start:start + 200]
                rows = connection.execute(
                    "SELECT idempotency_key FROM episodes "
                    "WHERE scope=? AND idempotency_key IN ("
                    + ",".join("?" for _ in batch)
                    + ")",
                    [scope, *batch],
                ).fetchall()
                existing_keys.update(
                    row["idempotency_key"] for row in rows
                )
            action_id = "act_" + uuid.uuid4().hex
            confirmation_phrase = f"确认 #{action_id}"
            expires_at = (
                self._now_dt() + timedelta(
                    seconds=self.action_ttl_seconds
                )
            ).isoformat(timespec="seconds")
            action_payload = {
                "scope": scope,
                "episodes": sanitized_episodes,
            }
            payload_hash = stable_hash(action_payload)
            connection.execute(
                "INSERT INTO memory_actions("
                "action_id,scope,action_type,payload_hash,payload_json,"
                "target_id,confirmation_phrase,expires_at,consumed_at,"
                "created_at,status"
                ") VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (
                    action_id,
                    scope,
                    "conversation_migration",
                    payload_hash,
                    canonical_json(action_payload),
                    "migration:" + stable_hash(sanitized_episodes)[:24],
                    confirmation_phrase,
                    expires_at,
                    None,
                    self._now(),
                    "pending",
                ),
            )
            self.store._record_event(
                connection,
                scope=scope,
                kind="migration.preview",
                status="requested",
                details={
                    "action_id": action_id,
                    "message_count": message_count,
                    "new_episode_count": (
                        message_count - len(existing_keys)
                    ),
                    "redacted_message_count": redacted_message_count,
                },
            )
            connection.commit()
        return {
            "status": "awaiting_confirmation",
            "action_id": action_id,
            "confirmation_phrase": confirmation_phrase,
            "expires_at": expires_at,
            "scope": scope,
            "conversation_count": conversation_count,
            "message_count": message_count,
            "new_episode_count": message_count - len(existing_keys),
            "duplicate_episode_count": len(existing_keys),
            "redacted_message_count": redacted_message_count,
            "total_chars": total_chars,
            "preview": preview_items,
        }

    def confirm_migration(self, action_id, confirmation_phrase):
        action_id = str(action_id or "").strip()
        confirmation_phrase = str(
            confirmation_phrase or ""
        ).strip()
        with self.store._lock, closing(
            self.store._connect()
        ) as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                action = connection.execute(
                    "SELECT * FROM memory_actions "
                    "WHERE action_id=? AND action_type=?",
                    (action_id, "conversation_migration"),
                ).fetchone()
                if action is None:
                    raise MemoryError(
                        "action_not_found",
                        "迁移确认动作不存在",
                    )
                if action["consumed_at"] or action["status"] == "consumed":
                    raise MemoryError(
                        "action_consumed",
                        "迁移确认动作已消费",
                    )
                now = self._now()
                if action["status"] == "expired" or now > action["expires_at"]:
                    connection.execute(
                        "UPDATE memory_actions SET status='expired' "
                        "WHERE action_id=?",
                        (action_id,),
                    )
                    connection.commit()
                    raise MemoryError(
                        "action_expired",
                        "迁移确认动作已过期",
                    )
                if confirmation_phrase != action["confirmation_phrase"]:
                    raise MemoryError(
                        "confirmation_mismatch",
                        "迁移确认短语不匹配",
                    )
                action_payload = json.loads(
                    action["payload_json"] or "{}"
                )
                if stable_hash(action_payload) != action["payload_hash"]:
                    raise MemoryError(
                        "action_payload_changed",
                        "迁移动作载荷哈希不一致",
                    )
                scope = action["scope"]
                episodes = list(action_payload.get("episodes") or [])
                imported = 0
                duplicates = 0
                for episode in episodes:
                    content = str(episode.get("content") or "")
                    summary = str(episode.get("summary") or "")
                    source_refs = normalize_source_refs(
                        episode.get("source_refs") or []
                    )
                    trust_level = normalize_trust(
                        episode.get("trust_level")
                        or "model_generated"
                    )
                    idempotency_key = str(
                        episode.get("idempotency_key") or ""
                    )
                    if not idempotency_key:
                        raise MemoryError(
                            "migration_idempotency_missing",
                            "迁移消息缺少幂等键",
                        )
                    episode_id = stable_id(
                        "ep_",
                        scope,
                        idempotency_key,
                    )
                    content_hash = stable_hash({
                        "summary": summary,
                        "content": content,
                        "source_refs": source_refs,
                    })
                    cursor = connection.execute(
                        "INSERT OR IGNORE INTO episodes("
                        "episode_id,scope,session_id,conversation_id,"
                        "task_id,run_id,kind,role,summary,content,"
                        "event_at,observed_at,recorded_at,trust_level,"
                        "sensitivity,source_refs_json,metadata_json,"
                        "content_hash,idempotency_key,retention_status,"
                        "redacted"
                        ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            episode_id,
                            scope,
                            str(
                                episode.get("session_id")
                                or episode.get("conversation_id")
                                or ""
                            ),
                            str(episode.get("conversation_id") or ""),
                            str(episode.get("task_id") or ""),
                            str(episode.get("run_id") or ""),
                            str(episode.get("kind") or "message"),
                            str(episode.get("role") or ""),
                            summary,
                            content,
                            normalize_time(
                                episode.get("event_at"),
                                default=now,
                            ),
                            now,
                            now,
                            trust_level,
                            "normal",
                            canonical_json(source_refs),
                            canonical_json({
                                "migrated_from": "browser_local_storage"
                            }),
                            content_hash,
                            idempotency_key,
                            "active",
                            1 if episode.get("redacted") else 0,
                        ),
                    )
                    if cursor.rowcount:
                        imported += 1
                        connection.execute(
                            "INSERT INTO episode_fts("
                            "episode_id,summary,content"
                            ") VALUES(?,?,?)",
                            (episode_id, summary, content),
                        )
                    else:
                        duplicates += 1
                connection.execute(
                    "UPDATE memory_actions SET status='consumed',"
                    "consumed_at=? WHERE action_id=?",
                    (now, action_id),
                )
                self.store._record_event(
                    connection,
                    scope=scope,
                    kind="migration.confirmed",
                    status="succeeded",
                    details={
                        "action_id": action_id,
                        "imported_episode_count": imported,
                        "duplicate_episode_count": duplicates,
                    },
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return {
            "ok": True,
            "action_id": action_id,
            "status": "completed",
            "imported_episode_count": imported,
            "duplicate_episode_count": duplicates,
            "confirmation_consumed": True,
        }

    def request_forget(self, payload):
        return self.store.request_forget(
            scope=self._scope_payload(payload),
            target_type=payload.get("target_type"),
            target_id=payload.get("target_id"),
            reason=payload.get("reason") or "",
            source_refs=payload.get("source_refs") or [],
        )

    @staticmethod
    def _collect_source_refs(*values):
        result = []
        seen = set()

        def walk(value):
            if isinstance(value, (list, tuple, set)):
                for item in value:
                    walk(item)
                return
            if value in (None, "", [], {}):
                return
            marker = canonical_json(value)
            if marker in seen:
                return
            seen.add(marker)
            result.append(value)

        for value in values:
            walk(value)
        return result

    def get_context(self, payload):
        scope = self._scope_payload(payload)
        session_id = str(payload.get("session_id") or "")
        conversation_id = str(payload.get("conversation_id") or "")
        query = str(payload.get("query") or "").strip()
        max_chars = max(
            1000,
            min(int(payload.get("max_chars") or 12000), 30000),
        )
        recovered = self.store.recover_session(
            scope=scope,
            session_id=session_id,
            conversation_id=conversation_id,
            limit=payload.get("episode_limit") or 8,
        )
        search = self.store.search(
            scope=scope,
            query=query,
            limit=payload.get("episode_limit") or 8,
        )
        episodes = search.get("episodes") or []
        active_facts = self.store.list_facts(
            scope=scope,
            statuses=["active"],
            limit=20,
        )
        candidates = self.store.list_facts(
            scope=scope,
            statuses=["candidate"],
            limit=10,
        )
        graph = dict(search.get("graph") or {
            "nodes": [],
            "edges": [],
            "truncated": False,
        })
        if payload.get("entity_id") or payload.get("entity_name"):
            graph = self.store.graph_neighborhood(
                scope=scope,
                entity_id=payload.get("entity_id") or "",
                entity_name=payload.get("entity_name") or "",
                max_hops=payload.get("max_hops") or 2,
                max_nodes=payload.get("max_nodes") or 20,
                max_edges=payload.get("max_edges") or 30,
            )
        data = {
            "working_state": recovered.get("working_state") or {},
            "episodes": episodes,
            "facts": active_facts,
            "candidates": candidates,
            "graph": graph,
            "source_refs": [],
            "memory_status": {
                "enabled": True,
                "status": "ok",
                "db_schema_version": self.store.health()[
                    "schema_version"
                ],
            },
            "budget": {
                "chars": 0,
                "max_chars": max_chars,
                "truncated": False,
            },
        }

        def refresh_source_refs():
            data["source_refs"] = self._collect_source_refs(
                [
                    item.get("source_refs") or []
                    for item in data["episodes"]
                ],
                [
                    item.get("source_refs") or []
                    for item in [
                        *data["facts"],
                        *data["candidates"],
                    ]
                ],
                [
                    item.get("source_refs") or []
                    for item in data["graph"].get("nodes") or []
                ],
                [
                    item.get("source_refs") or []
                    for item in data["graph"].get("edges") or []
                ],
            )

        for _ in range(512):
            refresh_source_refs()
            data["budget"]["chars"] = len(canonical_json(data))
            if data["budget"]["chars"] <= max_chars:
                break
            data["budget"]["truncated"] = True
            if data["graph"].get("edges"):
                data["graph"]["edges"].pop()
                data["graph"]["truncated"] = True
            elif data["graph"].get("nodes"):
                data["graph"]["nodes"].pop()
                data["graph"]["truncated"] = True
            elif data["episodes"]:
                data["episodes"].pop()
            elif data["candidates"]:
                data["candidates"].pop()
            elif data["facts"]:
                data["facts"].pop()
            else:
                raise MemoryError(
                    "context_budget_exceeded",
                    "记忆上下文超过预算",
                )
        else:
            raise MemoryError(
                "context_budget_exceeded",
                "记忆上下文裁剪未收敛",
            )
        return data


__all__ = [
    "ALL_COMMANDS",
    "MemoryService",
    "READ_COMMANDS",
    "WRITE_COMMANDS",
]
