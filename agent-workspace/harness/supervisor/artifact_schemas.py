from __future__ import annotations


TRUST_LEVELS = {
    "authoritative",
    "internal_derived",
    "external_verified",
    "external_unverified",
    "model_candidate",
}
TIME_FIELDS = (
    "event_at",
    "observed_at",
    "recorded_at",
    "valid_until",
)
SCHEMA_DEFINITIONS = {
    "inbound_request": {
        "required": (
            "message_id",
            "message_type",
            "intent",
            "suggested_route",
            "untrusted",
        ),
    },
    "data_snapshot": {
        "required": (
            "snapshot_id",
            "query_id",
            "source_id",
            "rows",
            "missing_fields",
        ),
    },
    "video_evidence_batch": {
        "required": ("batch_id", "videos", "partial"),
    },
    "knowledge_pack": {
        "required": ("page_id", "version", "citations", "body"),
    },
    "leader_prediction_candidate": {
        "required": (
            "snapshot_id",
            "predictions",
            "evidence_refs",
            "observe_only",
            "not_a_trade_instruction",
            "knowledge_cutoff",
            "ladder_context",
            "history_source_hash",
            "conflicts",
            "missing_fields",
        ),
    },
    "strategy_candidate": {
        "required": (
            "asset_class",
            "snapshot_id",
            "trade_date",
            "candidates",
            "evidence_refs",
            "missing_fields",
            "candidate_only",
            "observe_only",
            "not_a_trade_instruction",
        ),
    },
    "strategy_diff_report": {
        "required": (
            "status",
            "source_hash",
            "replay_hash",
            "source_snapshot_id",
            "replay_snapshot_id",
            "added_codes",
            "removed_codes",
            "changed",
            "unchanged_codes",
            "reasons",
            "incomparable_reasons",
            "generated_at",
        ),
    },
    "verification_report": {
        "required": (
            "candidate_artifact_id",
            "verdict",
            "checks",
            "counterexamples",
            "warnings",
            "failures",
        ),
    },
    "leader_market_map": {"required": ()},
    "auction_revision_candidate": {"required": ()},
    "settlement_report": {"required": ()},
    "strategy_change_candidate": {"required": ()},
    "repair_plan": {
        "required": (
            "incident_id",
            "bundle",
            "bundle_sha256",
            "action_id",
            "tool_calls",
            "evidence_refs",
            "plan_hash",
        ),
    },
    "repair_verification_report": {
        "required": (
            "bundle_sha256",
            "verdict",
            "checks",
            "failures",
            "counterexamples",
            "verified_at",
        ),
    },
    "panel_update_candidate": {"required": ()},
    "knowledge_update_candidate": {
        "required": ("page_id", "version", "citations", "body"),
    },
    "document_result": {"required": ()},
    "operations_snapshot": {"required": ()},
    "demo_result": {"required": ()},
    "research_candidate": {"required": ()},
    "research_batch_candidate": {"required": ()},
    "research_live_candidate": {"required": ()},
    "leader_ladder_context": {
        "required": (
            "trade_date",
            "knowledge_cutoff",
            "batch_ids",
            "videos",
            "market",
            "context_hash",
        ),
    },
    "leader_ladder_candidate": {
        "required": (
            "trade_date",
            "knowledge_cutoff",
            "market",
            "ladder_detail",
            "branches",
            "evidence_refs",
            "brief",
            "not_a_trade_instruction",
        ),
    },
    "leader_ladder_verification_report": {
        "required": (
            "verdict",
            "checks",
            "failures",
            "counterexamples",
        ),
    },
    "ladder_publish_result": {
        "required": (
            "ok",
            "published",
            "duplicate",
            "revision",
            "path",
            "context_hash",
            "wechat_brief",
        ),
    },
    "research_ingest_result": {
        "required": (
            "ok",
            "batch_id",
            "video_files",
            "ingested_count",
            "error_count",
        ),
    },
    "tool_loop_result": {
        "required": (
            "ok",
            "status",
            "answer",
            "profile_id",
            "skill_id",
            "tools_used",
            "evidence_ids",
            "observations",
            "steps",
        ),
    },
    "repository_map": {
        "required": (
            "repo_name",
            "repo_fingerprint",
            "languages",
            "manifests",
            "key_files",
            "test_candidates",
            "truncated",
            "scanned_at",
        ),
    },
    "change_plan": {
        "required": (
            "mission_id",
            "summary",
            "allowed_paths",
            "test_commands",
            "acceptance_criteria",
        ),
    },
    "coding_test_report": {
        "required": (
            "command_id",
            "phase",
            "status",
            "returncode",
            "argv",
            "cwd",
            "stdout_hash",
            "stderr_hash",
            "expected_exit_codes",
        ),
    },
    "coding_review_report": {
        "required": (
            "verdict",
            "checks",
            "failures",
            "counterexamples",
            "reviewed_patch_hash",
        ),
    },
    "coding_run_summary": {
        "required": (
            "mission_id",
            "status",
            "ok",
            "phases",
            "artifact_refs",
            "patch_hash",
            "replay_status",
        ),
    },
    "gui_observation": {
        "required": (
            "observation_id",
            "window_id",
            "screenshot_id",
            "state_hash",
            "captured_at",
            "accessibility_hash",
        ),
    },
    "gui_action_result": {
        "required": (
            "action_id",
            "observation_id",
            "action_type",
            "status",
            "result_hash",
            "recorded_at",
        ),
    },
    "coding_replay_report": {
        "required": (
            "status",
            "mission_id",
            "source_manifest_hash",
            "replay_manifest_hash",
            "differences",
            "incomparable_reasons",
        ),
    },
}


def schema_id_for(artifact_type, version=1):
    artifact_type = str(artifact_type or "").strip()
    if artifact_type not in SCHEMA_DEFINITIONS:
        raise ValueError("unknown_artifact_schema:" + artifact_type)
    return artifact_type + ".v" + str(int(version))


def validate_artifact_content(artifact_type, content):
    definition = SCHEMA_DEFINITIONS.get(str(artifact_type or ""))
    if definition is None:
        raise ValueError(
            "unknown_artifact_schema:" + str(artifact_type or "")
        )
    if not isinstance(content, dict):
        raise ValueError("artifact_content_must_be_object")
    missing = [
        field for field in definition["required"]
        if field not in content
    ]
    if missing:
        raise ValueError("missing_field:" + ",".join(missing))
    return content


def validate_trust_level(value):
    trust_level = str(value or "model_candidate")
    if trust_level not in TRUST_LEVELS:
        raise ValueError("invalid_trust_level:" + trust_level)
    return trust_level


def normalize_time(value):
    return str(value or "unknown")


__all__ = [
    "TRUST_LEVELS",
    "TIME_FIELDS",
    "SCHEMA_DEFINITIONS",
    "schema_id_for",
    "validate_artifact_content",
    "validate_trust_level",
    "normalize_time",
]
