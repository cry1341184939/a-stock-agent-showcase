from __future__ import annotations

import threading
from datetime import datetime, timedelta


OPEN_RECOVERABLE_STATES = {
    "pending",
    "acknowledged",
    "diagnosing",
    "planned",
    "verified",
}


def _parse_time(value):
    try:
        parsed = datetime.fromisoformat(str(value or ""))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.astimezone()
    return parsed


class RepairInspector:
    def __init__(self, store, probes, now_provider=None):
        self.store = store
        self.probes = tuple(probes or ())
        self.now_provider = now_provider or (
            lambda: datetime.now().astimezone()
        )

    def _recent(self, check_id, limit=20):
        return self.store.list_observations(check_id)[:limit]

    def _consecutive_failures(self, check_id, now, window_seconds):
        failures = []
        cutoff = now - timedelta(seconds=window_seconds)
        for item in self._recent(check_id):
            if item.get("status") != "failed":
                break
            observed_at = _parse_time(item.get("observed_at"))
            if observed_at is None or observed_at < cutoff:
                break
            failures.append(item)
        return failures

    def _consecutive_successes(self, check_id, limit):
        successes = []
        for item in self._recent(check_id):
            if item.get("status") != "ok":
                break
            successes.append(item)
            if len(successes) >= limit:
                break
        return successes

    def _open_incident(self, scope):
        for item in self.store.list_incidents():
            if item.get("scope") != scope:
                continue
            if item.get("status") in OPEN_RECOVERABLE_STATES:
                return item
        return None

    def run_once(self):
        current = self.now_provider()
        if current.tzinfo is None:
            current = current.astimezone()
        observations = []
        incidents = []
        for probe in self.probes:
            observation = probe.probe(current)
            if observation is None:
                continue
            self.store.save_observation(observation)
            observations.append(observation)
            if observation["status"] == "failed":
                failures = self._consecutive_failures(
                    probe.check_id,
                    current,
                    probe.failure_window_seconds,
                )
                if (
                    probe.immediate
                    or len(failures) >= probe.failure_threshold
                ):
                    incident = self.store.upsert_incident(
                        fingerprint=observation["incident_fingerprint"],
                        symptom=observation["fact"],
                        scope=probe.scope,
                        severity=observation["severity"],
                        evidence=observation,
                    )
                    incidents.append(incident)
            else:
                successes = self._consecutive_successes(
                    probe.check_id,
                    probe.recovery_threshold,
                )
                if len(successes) >= probe.recovery_threshold:
                    incident = self._open_incident(probe.scope)
                    if incident:
                        try:
                            if incident["status"] == "pending":
                                incident = self.store.transition(
                                    incident["incident_id"],
                                    "acknowledged",
                                )
                            resolved = self.store.transition(
                                incident["incident_id"],
                                "resolved",
                                evidence_patch={
                                    "reason": "deterministic_recovery",
                                    "observations": successes,
                                },
                            )
                            incidents.append(resolved)
                        except ValueError:
                            pass
        return {
            "observations": observations,
            "incidents": incidents,
        }


class RepairInspectorRunner:
    def __init__(self, inspector, *, interval_seconds=30):
        self.inspector = inspector
        self.interval_seconds = max(1.0, float(interval_seconds))
        self._stop = threading.Event()
        self._thread = None
        self._lock = threading.Lock()
        self._run_count = 0
        self._last_run_at = ""
        self._last_error = ""
        self._last_result = {}

    def run_once(self):
        with self._lock:
            try:
                result = dict(self.inspector.run_once() or {})
                ok = True
                error = ""
            except Exception as exc:
                result = {}
                ok = False
                error = type(exc).__name__ + ": " + str(exc)[:240]
            self._run_count += 1
            self._last_run_at = datetime.now().astimezone().isoformat(
                timespec="seconds"
            )
            self._last_error = error
            self._last_result = result
            return {
                "ok": ok,
                "run_count": self._run_count,
                "last_run_at": self._last_run_at,
                "last_error": error,
                "result": result,
            }

    def _loop(self):
        while not self._stop.is_set():
            self.run_once()
            self._stop.wait(self.interval_seconds)

    def start(self):
        if self._thread and self._thread.is_alive():
            return self.snapshot()
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop,
            name="repair-inspector",
            daemon=True,
        )
        self._thread.start()
        return self.snapshot()

    def stop(self):
        self._stop.set()
        thread = self._thread
        if thread and thread.is_alive():
            thread.join(timeout=3)
        self._thread = None

    def snapshot(self):
        with self._lock:
            return {
                "running": bool(
                    self._thread and self._thread.is_alive()
                    and not self._stop.is_set()
                ),
                "interval_seconds": self.interval_seconds,
                "run_count": self._run_count,
                "last_run_at": self._last_run_at,
                "last_error": self._last_error,
                "last_result": dict(self._last_result),
            }


__all__ = ["RepairInspector", "RepairInspectorRunner"]
