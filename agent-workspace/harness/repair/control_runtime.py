from __future__ import annotations

from .control import RepairControlService
from .inspector import RepairInspectorRunner
from .production import RepairProductionContext
from harness.coding.release_runtime import CodingReleaseRuntime


class RepairControlRuntime:
    def __init__(
        self,
        project_root,
        data_dir,
        *,
        supervisor_client=None,
        planner=None,
        reviewer=None,
        service_controller=None,
        process_lister=None,
        api_reader=None,
        inspection_interval_seconds=30,
    ):
        self.production = RepairProductionContext(
            project_root,
            data_dir,
            planner=planner,
            reviewer=reviewer,
            service_controller=service_controller,
            process_lister=process_lister,
            api_reader=api_reader,
        )
        self.inspector_runner = RepairInspectorRunner(
            self.production.inspector,
            interval_seconds=inspection_interval_seconds,
        )
        self.service = RepairControlService(
            store=self.production.store,
            supervisor_client=supervisor_client,
            verifier=self.production.verifier,
            executor=self.production.executor,
            inspection=self.inspector_runner,
        )
        self.release_runtime = CodingReleaseRuntime(
            project_root,
            data_dir,
            service_controller=self.production.service_controller,
        )
        self.release_service = self.release_runtime.service

    def start(self):
        self.inspector_runner.start()
        return self.service.health()

    def stop(self):
        self.inspector_runner.stop()

    def close(self):
        self.stop()
        self.release_runtime.close()
        self.production.close()


__all__ = ["RepairControlRuntime"]
