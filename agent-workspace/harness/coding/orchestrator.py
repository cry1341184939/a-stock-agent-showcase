from __future__ import annotations

from dataclasses import dataclass

from .contracts import validate_relative_paths
from .replay import build_code_replay_manifest


@dataclass(frozen=True)
class CodingTestPlan:
    red_commands: tuple
    targeted_commands: tuple
    full_commands: tuple

    def __post_init__(self):
        for name in (
            "red_commands",
            "targeted_commands",
            "full_commands",
        ):
            commands = tuple(getattr(self, name) or ())
            if not commands:
                raise ValueError(name + "_required")
            object.__setattr__(self, name, commands)


class CodingMissionOrchestrator:
    def __init__(
        self,
        *,
        worktree_manager,
        sandbox_runner,
        architect,
        coder,
        reviewer,
        gui_verifier=None,
        replay_environment=None,
    ):
        self.worktree_manager = worktree_manager
        self.sandbox_runner = sandbox_runner
        self.architect = architect
        self.coder = coder
        self.reviewer = reviewer
        self.gui_verifier = gui_verifier
        self.replay_environment = dict(replay_environment or {})

    def _run_commands(self, commands, worktree):
        reports = []
        for spec in commands:
            report = self.sandbox_runner.run(spec, worktree)
            reports.append(dict(report or {}))
            if not report.get("ok"):
                return reports
        return reports

    @staticmethod
    def _all_passed(reports):
        return bool(reports) and all(
            item.get("ok") and item.get("status") == "passed"
            for item in reports
        )

    def run(self, mission, test_plan):
        phases = []
        coder_write_count = 0
        reviewer_write_count = 0
        session = self.worktree_manager.prepare(mission)
        phases.append("worktree_prepare")
        worktree = session["worktree_path"]
        architecture = dict(
            self.architect.analyze(mission, session) or {}
        )
        phases.append("architecture")
        if not architecture.get("ok", True):
            return self._result(
                mission,
                session,
                status="architecture_failed",
                ok=False,
                phases=phases,
                coder_write_count=coder_write_count,
                reviewer_write_count=reviewer_write_count,
                architecture=architecture,
            )
        red_reports = self._run_commands(
            test_plan.red_commands,
            worktree,
        )
        phases.append("baseline_red")
        all_tests = [*red_reports]
        if not self._all_passed(red_reports):
            return self._result(
                mission,
                session,
                status="baseline_red_failed",
                ok=False,
                phases=phases,
                coder_write_count=coder_write_count,
                reviewer_write_count=reviewer_write_count,
                architecture=architecture,
                tests=all_tests,
            )
        allowed = set(mission.allowed_paths)
        review = {}
        bundle = {}
        coder_result = {}
        rounds = max(1, mission.max_review_rounds + 1)
        for _ in range(rounds):
            coder_write_count += 1
            coder_result = dict(
                self.coder.apply(
                    mission,
                    session,
                    architecture.get("change_plan") or {},
                )
                or {}
            )
            phases.append("patch")
            if not coder_result.get("ok", True):
                return self._result(
                    mission,
                    session,
                    status="coder_failed",
                    ok=False,
                    phases=phases,
                    coder_write_count=coder_write_count,
                    reviewer_write_count=reviewer_write_count,
                    architecture=architecture,
                    tests=all_tests,
                    coder=coder_result,
                )
            changed = validate_relative_paths(
                coder_result.get("changed_paths") or ()
            )
            if not changed:
                return self._result(
                    mission,
                    session,
                    status="no_changes",
                    ok=False,
                    phases=phases,
                    coder_write_count=coder_write_count,
                    reviewer_write_count=reviewer_write_count,
                    architecture=architecture,
                    tests=all_tests,
                    coder=coder_result,
                )
            if allowed and any(path not in allowed for path in changed):
                return self._result(
                    mission,
                    session,
                    status="coder_path_violation",
                    ok=False,
                    phases=phases,
                    coder_write_count=coder_write_count,
                    reviewer_write_count=reviewer_write_count,
                    architecture=architecture,
                    tests=all_tests,
                    coder=coder_result,
                )
            targeted = self._run_commands(
                test_plan.targeted_commands,
                worktree,
            )
            phases.append("targeted_tests")
            full = self._run_commands(
                test_plan.full_commands,
                worktree,
            )
            phases.append("full_tests")
            all_tests.extend(targeted)
            all_tests.extend(full)
            if not self._all_passed(targeted):
                return self._result(
                    mission,
                    session,
                    status="targeted_tests_failed",
                    ok=False,
                    phases=phases,
                    coder_write_count=coder_write_count,
                    reviewer_write_count=reviewer_write_count,
                    architecture=architecture,
                    tests=all_tests,
                    coder=coder_result,
                )
            if not self._all_passed(full):
                return self._result(
                    mission,
                    session,
                    status="full_tests_failed",
                    ok=False,
                    phases=phases,
                    coder_write_count=coder_write_count,
                    reviewer_write_count=reviewer_write_count,
                    architecture=architecture,
                    tests=all_tests,
                    coder=coder_result,
                )
            bundle = self.worktree_manager.collect_bundle(session)
            phases.append("candidate_bundle")
            phases.append("independent_review")
            review = dict(
                self.reviewer.review(
                    mission,
                    bundle,
                    all_tests,
                )
                or {}
            )
            verdict = str(review.get("verdict") or "")
            if verdict == "pass":
                break
            if verdict not in {"revise"}:
                return self._result(
                    mission,
                    session,
                    status="review_failed",
                    ok=False,
                    phases=phases,
                    coder_write_count=coder_write_count,
                    reviewer_write_count=reviewer_write_count,
                    architecture=architecture,
                    tests=all_tests,
                    coder=coder_result,
                    bundle=bundle,
                    review=review,
                )
        if review.get("verdict") != "pass":
            return self._result(
                mission,
                session,
                status="review_iteration_exhausted",
                ok=False,
                phases=phases,
                coder_write_count=coder_write_count,
                reviewer_write_count=reviewer_write_count,
                architecture=architecture,
                tests=all_tests,
                coder=coder_result,
                bundle=bundle,
                review=review,
            )
        gui_result = None
        if mission.gui_required:
            phases.append("gui_verify")
            if self.gui_verifier is None:
                return self._result(
                    mission,
                    session,
                    status="gui_verifier_unavailable",
                    ok=False,
                    phases=phases,
                    coder_write_count=coder_write_count,
                    reviewer_write_count=reviewer_write_count,
                    architecture=architecture,
                    tests=all_tests,
                    coder=coder_result,
                    bundle=bundle,
                    review=review,
                )
            gui_result = dict(
                self.gui_verifier.verify(
                    mission,
                    bundle,
                    all_tests,
                )
                or {}
            )
            if not gui_result.get("ok"):
                return self._result(
                    mission,
                    session,
                    status="gui_verification_failed",
                    ok=False,
                    phases=phases,
                    coder_write_count=coder_write_count,
                    reviewer_write_count=reviewer_write_count,
                    architecture=architecture,
                    tests=all_tests,
                    coder=coder_result,
                    bundle=bundle,
                    review=review,
                    gui=gui_result,
                )
        replay = build_code_replay_manifest(
            mission={
                "mission_id": mission.mission_id,
                "base_commit": session.get("base_commit") or "",
            },
            bundle=bundle,
            test_reports=all_tests,
            environment=self.replay_environment,
        )
        phases.append("replay")
        phases.append("waiting_user_approval")
        return self._result(
            mission,
            session,
            status="waiting_user_approval",
            ok=True,
            phases=phases,
            coder_write_count=coder_write_count,
            reviewer_write_count=reviewer_write_count,
            architecture=architecture,
            tests=all_tests,
            coder=coder_result,
            bundle=bundle,
            review=review,
            gui=gui_result,
            replay=replay,
        )

    @staticmethod
    def _result(
        mission,
        session,
        *,
        status,
        ok,
        phases=None,
        coder_write_count=0,
        reviewer_write_count=0,
        architecture=None,
        tests=None,
        coder=None,
        bundle=None,
        review=None,
        gui=None,
        replay=None,
    ):
        bundle = dict(bundle or {})
        return {
            "ok": bool(ok),
            "status": str(status),
            "phases": list(phases or []),
            "mission_id": mission.mission_id,
            "base_commit": str(session.get("base_commit") or ""),
            "architecture": dict(architecture or {}),
            "tests": list(tests or []),
            "coder": dict(coder or {}),
            "bundle": bundle,
            "review": dict(review or {}),
            "gui": dict(gui or {}),
            "replay": dict(replay or {}),
            "metrics": {
                "coder_write_count": int(coder_write_count),
                "reviewer_write_count": int(reviewer_write_count),
                "test_command_count": len(list(tests or [])),
            },
            "artifacts": {
                "repository_map": dict(
                    (architecture or {}).get("repository_map") or {}
                ),
                "change_plan": dict(
                    (architecture or {}).get("change_plan") or {}
                ),
                "patch_hash": str(bundle.get("diff_hash") or ""),
            },
        }


__all__ = [
    "CodingMissionOrchestrator",
    "CodingTestPlan",
]
