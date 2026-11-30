"""Deterministic relation graph projection for leader-ladder research."""

from __future__ import annotations

import hashlib
import json
import math
import re
import unicodedata
import copy


RELATION_SCHEMA_VERSION = "leader_ladder_relation_graph_v1"
MAX_STOCK_NODES = 24
MAX_NODES = 160
MAX_EDGES = 480

NODE_KINDS = {"theme", "branch", "stock"}
NODE_STATUSES = {"active", "watch", "retired", "unverified"}
STOCK_ROLES = {
    "market_leader",
    "branch_leader",
    "same_tier_competitor",
    "vanguard",
    "capacity_anchor",
    "catchup_candidate",
    "follower",
    "retired",
}
EDGE_TYPES = {
    "contains",
    "leads",
    "competes",
    "supports",
    "substitutes",
    "succeeds",
    "co_occurs",
}
EDGE_STATUSES = {
    "candidate",
    "confirmed_by_market",
    "disputed",
    "expired",
}
SOURCE_TYPES = {
    "market",
    "video",
    "author_claim",
    "model_inference",
    "data_missing",
}

_STOCK_CODE_RE = re.compile(r"^\d{6}$")
_CODE_IN_TEXT_RE = re.compile(r"(?<!\d)(\d{6})(?!\d)")
_WHITESPACE_RE = re.compile(r"\s+")


def _clean_text(value, field):
    text = unicodedata.normalize(
        "NFC",
        str(value if value is not None else "").strip(),
    )
    text = _WHITESPACE_RE.sub(" ", text)
    if not text:
        raise ValueError("relation_" + field + "_required")
    return text


def _confidence(value):
    if isinstance(value, bool):
        raise ValueError("relation_inference_confidence_invalid")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(
            "relation_inference_confidence_invalid"
        ) from None
    if not math.isfinite(number) or number < 0 or number > 1:
        raise ValueError("relation_inference_confidence_invalid")
    return round(number, 6)


def _evidence_refs(value):
    if not isinstance(value, (list, tuple)):
        raise ValueError("relation_evidence_refs_required")
    refs = sorted({
        _clean_text(item, "evidence_ref")
        for item in value
        if str(item or "").strip()
    })
    if not refs:
        raise ValueError("relation_evidence_refs_required")
    return refs


def _source_type(value):
    text = str(value or "").strip()
    if text not in SOURCE_TYPES:
        raise ValueError("relation_source_type_invalid")
    return text


def _node_status(value):
    text = str(value or "").strip()
    if text not in NODE_STATUSES:
        raise ValueError("relation_node_status_invalid")
    return text


def _edge_status(value):
    text = str(value or "").strip()
    if text not in EDGE_STATUSES:
        raise ValueError("relation_edge_status_invalid")
    return text


def _stock_roles(value):
    if not isinstance(value, (list, tuple)) or not value:
        raise ValueError("relation_stock_roles_required")
    roles = sorted({
        str(item or "").strip()
        for item in value
        if str(item or "").strip()
    })
    if not roles or any(role not in STOCK_ROLES for role in roles):
        raise ValueError("relation_stock_roles_invalid")
    return roles


def _canonical_json(value):
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def relation_graph_hash(graph):
    return hashlib.sha256(
        _canonical_json(graph).encode("utf-8")
    ).hexdigest()


def _node_identity(kind, name, code):
    if kind == "stock":
        return "stock:" + code
    return kind + ":" + name


def _edge_id(edge_type, source, target):
    digest = hashlib.sha256(
        (edge_type + "|" + source + "|" + target).encode("utf-8")
    ).hexdigest()
    return "relation_" + digest[:32]


def _change(
    kind,
    entity_type,
    entity_id,
    before,
    after,
    *,
    trade_date,
    previous_revision,
    current_revision,
    previous_graph_hash,
    current_graph_hash,
):
    seed = _canonical_json({
        "kind": kind,
        "entity_type": entity_type,
        "entity_id": entity_id,
        "before": before,
        "after": after,
        "previous_revision": previous_revision,
        "current_revision": current_revision,
    })
    source = after if isinstance(after, dict) else before or {}
    return {
        "change_id": "relchg_" + hashlib.sha256(
            seed.encode("utf-8")
        ).hexdigest()[:24],
        "kind": kind,
        "entity_type": entity_type,
        "entity_id": entity_id,
        "before": before,
        "after": after,
        "trade_date": trade_date,
        "previous_revision": int(previous_revision),
        "current_revision": int(current_revision),
        "previous_graph_hash": previous_graph_hash,
        "current_graph_hash": current_graph_hash,
        "reason": str(
            source.get("reason")
            or "当前关系图未再产出该对象"
        ),
        "source_type": str(
            source.get("source_type") or "model_inference"
        ),
        "evidence_refs": list(source.get("evidence_refs") or []),
    }


def normalize_relation_graph(
    raw_graph,
    *,
    mentioned_stock_codes,
    trade_date,
    market_as_of,
    knowledge_cutoff,
):
    if not isinstance(raw_graph, dict):
        raise ValueError("relation_graph_required")
    raw_nodes = raw_graph.get("nodes")
    raw_edges = raw_graph.get("edges")
    if not isinstance(raw_nodes, list) or not raw_nodes:
        raise ValueError("relation_nodes_required")
    if not isinstance(raw_edges, list):
        raise ValueError("relation_edges_required")
    if len(raw_nodes) > MAX_NODES:
        raise ValueError("relation_nodes_too_many")
    if len(raw_edges) > MAX_EDGES:
        raise ValueError("relation_edges_too_many")

    mentioned = {
        str(item or "").strip()
        for item in mentioned_stock_codes or ()
        if str(item or "").strip()
    }
    nodes = []
    ref_to_id = {}
    node_ids = set()
    stock_codes = set()
    for raw in raw_nodes:
        if not isinstance(raw, dict):
            raise ValueError("relation_node_not_object")
        ref = _clean_text(raw.get("ref"), "node_ref")
        if ref in ref_to_id:
            raise ValueError("relation_node_ref_duplicate")
        kind = str(raw.get("kind") or "").strip()
        if kind not in NODE_KINDS:
            raise ValueError("relation_node_kind_invalid")
        name = _clean_text(raw.get("name"), "node_name")
        code = ""
        roles = []
        if kind == "stock":
            code = str(raw.get("code") or "").strip()
            if not _STOCK_CODE_RE.fullmatch(code):
                raise ValueError("relation_stock_code_invalid")
            if mentioned and code not in mentioned:
                raise ValueError("relation_stock_not_mentioned")
            if code in stock_codes:
                raise ValueError("relation_stock_duplicate")
            stock_codes.add(code)
            roles = _stock_roles(raw.get("roles"))
        node_id = _node_identity(kind, name, code)
        if node_id in node_ids:
            raise ValueError("relation_node_duplicate_id")
        node_ids.add(node_id)
        ref_to_id[ref] = node_id
        node = {
            "id": node_id,
            "kind": kind,
            "name": name,
            "roles": roles,
            "status": _node_status(raw.get("status")),
            "reason": _clean_text(raw.get("reason"), "node_reason"),
            "source_type": _source_type(raw.get("source_type")),
            "inference_confidence": _confidence(
                raw.get("inference_confidence")
            ),
            "evidence_refs": _evidence_refs(
                raw.get("evidence_refs")
            ),
        }
        if kind == "stock":
            node["code"] = code
        nodes.append(node)
    if len(stock_codes) > MAX_STOCK_NODES:
        raise ValueError("relation_stocks_too_many")

    edges = []
    edge_ids = set()
    for raw in raw_edges:
        if not isinstance(raw, dict):
            raise ValueError("relation_edge_not_object")
        source_ref = _clean_text(raw.get("source_ref"), "edge_source")
        target_ref = _clean_text(raw.get("target_ref"), "edge_target")
        if source_ref not in ref_to_id or target_ref not in ref_to_id:
            raise ValueError("relation_edge_endpoint_missing")
        source = ref_to_id[source_ref]
        target = ref_to_id[target_ref]
        if source == target:
            raise ValueError("relation_self_edge")
        edge_type = str(raw.get("type") or "").strip()
        if edge_type not in EDGE_TYPES:
            raise ValueError("relation_edge_type_invalid")
        edge_id = _edge_id(edge_type, source, target)
        if edge_id in edge_ids:
            raise ValueError("relation_edge_duplicate")
        edge_ids.add(edge_id)
        edges.append({
            "id": edge_id,
            "type": edge_type,
            "source": source,
            "target": target,
            "status": _edge_status(raw.get("status")),
            "reason": _clean_text(raw.get("reason"), "edge_reason"),
            "source_type": _source_type(raw.get("source_type")),
            "inference_confidence": _confidence(
                raw.get("inference_confidence")
            ),
            "evidence_refs": _evidence_refs(
                raw.get("evidence_refs")
            ),
        })

    graph = {
        "schema_version": RELATION_SCHEMA_VERSION,
        "trade_date": _clean_text(trade_date, "trade_date"),
        "market_as_of": _clean_text(
            market_as_of,
            "market_as_of",
        ),
        "knowledge_cutoff": _clean_text(
            knowledge_cutoff,
            "knowledge_cutoff",
        ),
        "nodes": sorted(
            nodes,
            key=lambda item: (item["kind"], item["id"]),
        ),
        "edges": sorted(
            edges,
            key=lambda item: item["id"],
        ),
    }
    validate_relation_graph(
        graph,
        mentioned_stock_codes=mentioned,
    )
    return graph


def validate_relation_graph(
    graph,
    *,
    mentioned_stock_codes=None,
    expected_trade_date=None,
    expected_market_as_of=None,
    expected_knowledge_cutoff=None,
):
    errors = []
    if not isinstance(graph, dict):
        raise ValueError("relation_graph_required")
    if graph.get("schema_version") != RELATION_SCHEMA_VERSION:
        errors.append("relation_schema_version_invalid")
    for field, expected in (
        ("trade_date", expected_trade_date),
        ("market_as_of", expected_market_as_of),
        ("knowledge_cutoff", expected_knowledge_cutoff),
    ):
        if expected is None:
            continue
        expected_text = str(expected or "").strip()
        actual_text = str(graph.get(field) or "").strip()
        if not expected_text:
            errors.append("relation_" + field + "_required")
        elif actual_text != expected_text:
            errors.append("relation_" + field + "_mismatch")
    nodes = graph.get("nodes")
    edges = graph.get("edges")
    if not isinstance(nodes, list):
        errors.append("relation_nodes_required")
        nodes = []
    if not isinstance(edges, list):
        errors.append("relation_edges_required")
        edges = []
    if len(nodes) > MAX_NODES:
        errors.append("relation_nodes_too_many")
    if len(edges) > MAX_EDGES:
        errors.append("relation_edges_too_many")

    mentioned = {
        str(item or "").strip()
        for item in mentioned_stock_codes or ()
        if str(item or "").strip()
    }
    node_ids = set()
    stock_codes = set()
    for node in nodes:
        if not isinstance(node, dict):
            errors.append("relation_node_not_object")
            continue
        node_id = str(node.get("id") or "").strip()
        if not node_id or node_id in node_ids:
            errors.append("relation_node_id_invalid")
        node_ids.add(node_id)
        kind = str(node.get("kind") or "").strip()
        if kind not in NODE_KINDS:
            errors.append("relation_node_kind_invalid")
        name = str(node.get("name") or "")
        if not name.strip():
            errors.append("relation_node_name_required")
        if node.get("status") not in NODE_STATUSES:
            errors.append("relation_node_status_invalid")
        if node.get("source_type") not in SOURCE_TYPES:
            errors.append("relation_source_type_invalid")
        if not list(node.get("evidence_refs") or []):
            errors.append("relation_evidence_refs_required")
        if not str(node.get("reason") or "").strip():
            errors.append("relation_node_reason_required")
        try:
            _confidence(node.get("inference_confidence"))
        except ValueError:
            errors.append("relation_inference_confidence_invalid")
        if kind == "stock":
            code = str(node.get("code") or "")
            if not _STOCK_CODE_RE.fullmatch(code):
                errors.append("relation_stock_code_invalid")
            elif node_id != _node_identity(kind, name, code):
                errors.append("relation_node_id_invalid")
            if mentioned and code not in mentioned:
                errors.append("relation_stock_not_mentioned")
            if code in stock_codes:
                errors.append("relation_stock_duplicate")
            stock_codes.add(code)
            try:
                _stock_roles(node.get("roles"))
            except ValueError:
                errors.append("relation_stock_roles_invalid")
        elif kind in NODE_KINDS and name.strip():
            if node_id != _node_identity(kind, name, ""):
                errors.append("relation_node_id_invalid")
    if len(stock_codes) > MAX_STOCK_NODES:
        errors.append("relation_stocks_too_many")

    edge_ids = set()
    for edge in edges:
        if not isinstance(edge, dict):
            errors.append("relation_edge_not_object")
            continue
        edge_id = str(edge.get("id") or "").strip()
        if not edge_id or edge_id in edge_ids:
            errors.append("relation_edge_id_invalid")
        edge_ids.add(edge_id)
        source = str(edge.get("source") or "").strip()
        target = str(edge.get("target") or "").strip()
        if source not in node_ids or target not in node_ids:
            errors.append("relation_edge_endpoint_missing")
        if source and source == target:
            errors.append("relation_self_edge")
        edge_type = str(edge.get("type") or "").strip()
        if edge_type not in EDGE_TYPES:
            errors.append("relation_edge_type_invalid")
        elif source and target and edge_id != _edge_id(
            edge_type,
            source,
            target,
        ):
            errors.append("relation_edge_id_invalid")
        if edge.get("status") not in EDGE_STATUSES:
            errors.append("relation_edge_status_invalid")
        if edge.get("source_type") not in SOURCE_TYPES:
            errors.append("relation_source_type_invalid")
        if not list(edge.get("evidence_refs") or []):
            errors.append("relation_evidence_refs_required")
        if not str(edge.get("reason") or "").strip():
            errors.append("relation_edge_reason_required")
        try:
            _confidence(edge.get("inference_confidence"))
        except ValueError:
            errors.append("relation_inference_confidence_invalid")
    if errors:
        raise ValueError(errors[0])
    return []


def _candidate_stock_codes(candidate):
    codes = set()
    ladder = (candidate or {}).get("ladder_detail")
    if isinstance(ladder, dict):
        for items in ladder.values():
            if not isinstance(items, list):
                continue
            for item in items:
                if isinstance(item, dict):
                    code = str(
                        item.get("code")
                        or item.get("stock_code")
                        or ""
                    ).strip()
                    if _STOCK_CODE_RE.fullmatch(code):
                        codes.add(code)
    for branch in (candidate or {}).get("branches") or []:
        if not isinstance(branch, dict):
            continue
        for field in (
            "leaders",
            "representatives",
            "members",
            "stocks",
        ):
            for item in branch.get(field) or []:
                matches = _CODE_IN_TEXT_RE.findall(str(item or ""))
                codes.update(matches)
        code = str(branch.get("capacity_anchor") or "").strip()
        if _STOCK_CODE_RE.fullmatch(code):
            codes.add(code)
    return codes


def build_fallback_relation_graph(
    *,
    candidate,
    mentioned_stock_codes,
    trade_date,
    market_as_of,
    knowledge_cutoff,
):
    candidate = dict(candidate or {})
    evidence = candidate.get("evidence_refs") or []
    if not list(evidence):
        raise ValueError("relation_evidence_refs_required")
    mentioned = {
        str(item or "").strip()
        for item in mentioned_stock_codes or ()
        if _STOCK_CODE_RE.fullmatch(str(item or "").strip())
    }
    stock_names = {}
    stock_roles = {}
    ladder = candidate.get("ladder_detail")
    if isinstance(ladder, dict):
        for items in ladder.values():
            if not isinstance(items, list):
                continue
            for item in items:
                if not isinstance(item, dict):
                    continue
                code = str(
                    item.get("code")
                    or item.get("stock_code")
                    or ""
                ).strip()
                if code not in mentioned:
                    continue
                stock_names.setdefault(
                    code,
                    str(item.get("name") or code).strip(),
                )
                stock_roles.setdefault(code, set()).add("follower")

    raw_nodes = []
    raw_edges = []
    branch_stocks = {}
    for index, branch in enumerate(candidate.get("branches") or []):
        if not isinstance(branch, dict):
            continue
        branch_name = str(
            branch.get("name")
            or branch.get("branch_id")
            or ""
        ).strip()
        if not branch_name:
            continue
        branch_ref = "branch_" + str(index)
        raw_nodes.append({
            "ref": branch_ref,
            "kind": "branch",
            "name": branch_name,
            "status": "active",
            "source_type": "model_inference",
            "reason": "旧版候选未提供关系图，按现有分支结构兼容生成",
            "inference_confidence": 0.5,
            "evidence_refs": list(evidence),
        })
        codes = set()
        for field in (
            "leaders",
            "representatives",
            "members",
            "stocks",
        ):
            for item in branch.get(field) or []:
                codes.update(
                    code
                    for code in _CODE_IN_TEXT_RE.findall(
                        str(item or "")
                    )
                    if code in mentioned
                )
        capacity = str(
            branch.get("capacity_anchor") or ""
        ).strip()
        if capacity in mentioned:
            codes.add(capacity)
            stock_roles.setdefault(
                capacity,
                set(),
            ).add("capacity_anchor")
        for code in branch.get("leaders") or []:
            code_text = str(code or "").strip()
            if code_text in mentioned:
                stock_roles.setdefault(
                    code_text,
                    set(),
                ).add("branch_leader")
        branch_stocks[branch_ref] = codes

    if not branch_stocks:
        branch_ref = "branch_unclassified"
        raw_nodes.append({
            "ref": branch_ref,
            "kind": "branch",
            "name": "未归类梯队",
            "status": "unverified",
            "source_type": "model_inference",
            "reason": "旧版候选未提供关系图，按现有梯队结构兼容生成",
            "inference_confidence": 0.5,
            "evidence_refs": list(evidence),
        })
        branch_stocks[branch_ref] = set(mentioned)

    for code in sorted(mentioned):
        roles = stock_roles.get(code) or {"follower"}
        if roles == {"follower"} and code in {
            item
            for branch in (candidate.get("branches") or [])
            if isinstance(branch, dict)
            for item in (branch.get("leaders") or [])
            if str(item or "").strip() in mentioned
        }:
            roles.add("branch_leader")
        raw_nodes.append({
            "ref": "stock_" + code,
            "kind": "stock",
            "code": code,
            "name": stock_names.get(code, code),
            "roles": sorted(roles),
            "status": "active",
            "source_type": "model_inference",
            "reason": "旧版候选未提供关系图，按现有梯队结构兼容生成",
            "inference_confidence": 0.5,
            "evidence_refs": list(evidence),
        })
    for branch_ref, codes in branch_stocks.items():
        for code in sorted(codes):
            if code not in mentioned:
                continue
            raw_edges.append({
                "source_ref": branch_ref,
                "target_ref": "stock_" + code,
                "type": "contains",
                "status": "candidate",
                "source_type": "model_inference",
                "reason": "旧版候选分支成员兼容映射",
                "inference_confidence": 0.5,
                "evidence_refs": list(evidence),
            })

    return normalize_relation_graph(
        {"nodes": raw_nodes, "edges": raw_edges},
        mentioned_stock_codes=mentioned,
        trade_date=trade_date,
        market_as_of=market_as_of,
        knowledge_cutoff=knowledge_cutoff,
    )


def project_relation_graph(candidate, context):
    candidate = dict(candidate or {})
    context = dict(context or {})
    mentioned = {
        str(item or "").strip()
        for item in candidate.get("mentioned_stock_codes") or ()
        if _STOCK_CODE_RE.fullmatch(str(item or "").strip())
    }
    if not mentioned:
        mentioned = _candidate_stock_codes(candidate)
    market = context.get("market") or {}
    market_as_of = str(
        market.get("as_of")
        or candidate.get("as_of")
        or ""
    ).strip()
    trade_date = str(
        context.get("trade_date")
        or candidate.get("trade_date")
        or ""
    ).strip()
    knowledge_cutoff = str(
        context.get("knowledge_cutoff")
        or candidate.get("knowledge_cutoff")
        or ""
    ).strip()
    raw_graph = candidate.get("relation_graph")
    if (
        isinstance(raw_graph, dict)
        and raw_graph.get("schema_version") == RELATION_SCHEMA_VERSION
        and all(
            isinstance(item, dict) and item.get("id")
            for item in raw_graph.get("nodes") or []
        )
        and list(raw_graph.get("nodes") or [])
    ):
        validate_relation_graph(
            raw_graph,
            mentioned_stock_codes=mentioned,
            expected_trade_date=trade_date,
            expected_market_as_of=market_as_of,
            expected_knowledge_cutoff=knowledge_cutoff,
        )
        graph = copy.deepcopy(raw_graph)
    elif (
        not isinstance(raw_graph, dict)
        or not list(raw_graph.get("nodes") or [])
    ):
        graph = build_fallback_relation_graph(
            candidate=candidate,
            mentioned_stock_codes=mentioned,
            trade_date=trade_date,
            market_as_of=market_as_of,
            knowledge_cutoff=knowledge_cutoff,
        )
    else:
        graph = normalize_relation_graph(
            raw_graph,
            mentioned_stock_codes=mentioned,
            trade_date=trade_date,
            market_as_of=market_as_of,
            knowledge_cutoff=knowledge_cutoff,
        )

    previous_payload = (
        (context.get("previous_snapshot") or {}).get("payload")
        or {}
    )
    previous_graph = previous_payload.get("relation_graph")
    if not isinstance(previous_graph, dict):
        previous_graph = {
            "schema_version": RELATION_SCHEMA_VERSION,
            "nodes": [],
            "edges": [],
        }
    previous_revision = int(
        previous_payload.get("revision") or 0
    )
    graph_hash = relation_graph_hash(graph)
    previous_graph_hash = (
        relation_graph_hash(previous_graph)
        if previous_graph.get("nodes") or previous_graph.get("edges")
        else ""
    )
    changes = diff_relation_graphs(
        previous_graph,
        graph,
        trade_date=trade_date,
        previous_revision=previous_revision,
        current_revision=previous_revision + 1,
    )
    candidate["mentioned_stock_codes"] = sorted(mentioned)
    candidate["relation_schema_version"] = RELATION_SCHEMA_VERSION
    candidate["relation_graph"] = graph
    candidate["relation_changes"] = changes
    candidate["graph_hash"] = graph_hash
    candidate["previous_graph_hash"] = previous_graph_hash
    return candidate


def diff_relation_graphs(
    previous,
    current,
    *,
    trade_date,
    previous_revision,
    current_revision,
):
    previous = (
        previous
        if isinstance(previous, dict)
        else {"nodes": [], "edges": []}
    )
    current = (
        current
        if isinstance(current, dict)
        else {"nodes": [], "edges": []}
    )
    previous_nodes = {
        str(item.get("id") or ""): item
        for item in previous.get("nodes") or []
        if isinstance(item, dict)
    }
    current_nodes = {
        str(item.get("id") or ""): item
        for item in current.get("nodes") or []
        if isinstance(item, dict)
    }
    previous_edges = {
        str(item.get("id") or ""): item
        for item in previous.get("edges") or []
        if isinstance(item, dict)
    }
    current_edges = {
        str(item.get("id") or ""): item
        for item in current.get("edges") or []
        if isinstance(item, dict)
    }
    previous_hash = (
        relation_graph_hash(previous)
        if previous.get("nodes") or previous.get("edges")
        else ""
    )
    current_hash = (
        relation_graph_hash(current)
        if current.get("nodes") or current.get("edges")
        else ""
    )
    changes = []

    for node_id in sorted(current_nodes.keys() - previous_nodes.keys()):
        changes.append(_change(
            "node_added",
            "node",
            node_id,
            None,
            current_nodes[node_id],
            trade_date=trade_date,
            previous_revision=previous_revision,
            current_revision=current_revision,
            previous_graph_hash=previous_hash,
            current_graph_hash=current_hash,
        ))
    for node_id in sorted(previous_nodes.keys() - current_nodes.keys()):
        changes.append(_change(
            "node_removed",
            "node",
            node_id,
            previous_nodes[node_id],
            None,
            trade_date=trade_date,
            previous_revision=previous_revision,
            current_revision=current_revision,
            previous_graph_hash=previous_hash,
            current_graph_hash=current_hash,
        ))
    for node_id in sorted(previous_nodes.keys() & current_nodes.keys()):
        before = previous_nodes[node_id]
        after = current_nodes[node_id]
        if before.get("status") != after.get("status"):
            changes.append(_change(
                "node_status_changed",
                "node",
                node_id,
                before,
                after,
                trade_date=trade_date,
                previous_revision=previous_revision,
                current_revision=current_revision,
                previous_graph_hash=previous_hash,
                current_graph_hash=current_hash,
            ))
        if sorted(before.get("roles") or []) != sorted(
            after.get("roles") or []
        ):
            changes.append(_change(
                "node_role_changed",
                "node",
                node_id,
                before,
                after,
                trade_date=trade_date,
                previous_revision=previous_revision,
                current_revision=current_revision,
                previous_graph_hash=previous_hash,
                current_graph_hash=current_hash,
            ))

    for edge_id in sorted(current_edges.keys() - previous_edges.keys()):
        edge = current_edges[edge_id]
        kind = (
            "leadership_succession"
            if edge.get("type") == "succeeds"
            else "edge_added"
        )
        changes.append(_change(
            kind,
            "edge",
            edge_id,
            None,
            edge,
            trade_date=trade_date,
            previous_revision=previous_revision,
            current_revision=current_revision,
            previous_graph_hash=previous_hash,
            current_graph_hash=current_hash,
        ))
    for edge_id in sorted(previous_edges.keys() - current_edges.keys()):
        changes.append(_change(
            "edge_removed",
            "edge",
            edge_id,
            previous_edges[edge_id],
            None,
            trade_date=trade_date,
            previous_revision=previous_revision,
            current_revision=current_revision,
            previous_graph_hash=previous_hash,
            current_graph_hash=current_hash,
        ))
    for edge_id in sorted(previous_edges.keys() & current_edges.keys()):
        before = previous_edges[edge_id]
        after = current_edges[edge_id]
        if before.get("status") != after.get("status"):
            changes.append(_change(
                "edge_status_changed",
                "edge",
                edge_id,
                before,
                after,
                trade_date=trade_date,
                previous_revision=previous_revision,
                current_revision=current_revision,
                previous_graph_hash=previous_hash,
                current_graph_hash=current_hash,
            ))
        if sorted(before.get("evidence_refs") or []) != sorted(
            after.get("evidence_refs") or []
        ):
            changes.append(_change(
                "edge_evidence_changed",
                "edge",
                edge_id,
                before,
                after,
                trade_date=trade_date,
                previous_revision=previous_revision,
                current_revision=current_revision,
                previous_graph_hash=previous_hash,
                current_graph_hash=current_hash,
            ))
    return sorted(
        changes,
        key=lambda item: (item["change_id"],),
    )


def replay_relation_history(payloads):
    events = sorted(
        [
            item for item in payloads or []
            if isinstance(item, dict)
        ],
        key=lambda item: (
            str(item.get("trade_date") or ""),
            int(item.get("revision") or 0),
        ),
    )
    if not events:
        return {
            "ok": True,
            "versions": 0,
            "latest_graph": None,
            "changes": [],
        }
    try:
        previous = None
        previous_revision = 0
        changes = []
        for index, event in enumerate(events):
            graph = event.get("relation_graph")
            validate_relation_graph(graph)
            current_revision = int(event.get("revision") or 0)
            if index > 0:
                changes.extend(diff_relation_graphs(
                    previous,
                    graph,
                    trade_date=str(event.get("trade_date") or ""),
                    previous_revision=previous_revision,
                    current_revision=current_revision,
                ))
            previous = graph
            previous_revision = current_revision
        return {
            "ok": True,
            "versions": len(events),
            "latest_graph": previous,
            "changes": changes,
        }
    except (TypeError, ValueError) as exc:
        return {
            "ok": False,
            "versions": len(events),
            "latest_graph": None,
            "changes": [],
            "error": str(exc),
        }


__all__ = [
    "EDGE_STATUSES",
    "EDGE_TYPES",
    "NODE_KINDS",
    "NODE_STATUSES",
    "RELATION_SCHEMA_VERSION",
    "SOURCE_TYPES",
    "STOCK_ROLES",
    "build_fallback_relation_graph",
    "diff_relation_graphs",
    "normalize_relation_graph",
    "project_relation_graph",
    "relation_graph_hash",
    "replay_relation_history",
    "validate_relation_graph",
]
