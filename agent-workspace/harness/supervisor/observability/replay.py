from __future__ import annotations

from harness.contracts import stable_hash


def replay_run(events):
    rows = sorted(
        [dict(item) for item in events or () if isinstance(item, dict)],
        key=lambda item: (int(item.get("sequence") or 0), str(item.get("event_id") or "")),
    )
    if not rows:
        return {"status": "incomparable", "reason": "events_missing", "events": 0}
    expected = 1
    previous_hash = ""
    spans = set()
    for event in rows:
        if int(event.get("sequence") or 0) != expected:
            return {"status": "incomplete", "reason": "sequence_gap", "events": len(rows)}
        if str(event.get("previous_hash") or "") != previous_hash:
            return {"status": "incomplete", "reason": "hash_chain_broken", "events": len(rows)}
        payload = {key: value for key, value in event.items() if key != "event_hash"}
        if event.get("event_hash") and stable_hash(payload) != event.get("event_hash"):
            return {"status": "different", "reason": "event_hash_mismatch", "events": len(rows)}
        parent = str(event.get("parent_span_id") or "")
        if parent and parent not in spans:
            return {"status": "incomplete", "reason": "parent_span_missing", "events": len(rows)}
        spans.add(str(event.get("span_id") or ""))
        previous_hash = str(event.get("event_hash") or "")
        expected += 1
    return {
        "status": "match",
        "reason": "event_chain_verified",
        "events": len(rows),
        "last_hash": previous_hash,
        "side_effects_replayed": False,
    }


__all__ = ["replay_run"]
