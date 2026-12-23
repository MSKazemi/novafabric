"""SIMULATED MLflow: an in-memory stand-in. It is NOT MLflow and contacts nothing.

It has only the ``MlflowClient`` methods that ``link_run``, ``check_link`` and
``publish_run`` call, so the demo shows what NovaFabric does with the answers,
not how a real tracking server behaves.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any


class SimulatedMlflow:
    def __init__(self) -> None:
        self.runs: dict[str, SimpleNamespace] = {}
        #: While True every call fails, as an unreachable server would.
        self.down = False
        #: The next ``create_run`` stores the run, then loses the answer.
        self.lose_next_create = False

    def _reach(self) -> None:
        if self.down:
            raise ConnectionError("simulated outage")

    def add_run(self, tags: dict[str, str] | None = None, status: str = "FINISHED") -> str:
        """A run as the training code would have logged it (not part of the client API)."""
        run_id = f"sim{len(self.runs):029d}"
        self.runs[run_id] = SimpleNamespace(
            info=SimpleNamespace(run_id=run_id, status=status, lifecycle_stage="active"),
            data=SimpleNamespace(tags=dict(tags or {})),
        )
        return run_id

    def get_run(self, run_id: str) -> Any:
        self._reach()
        return self.runs[run_id]

    def set_tag(self, run_id: str, key: str, value: Any) -> None:
        self._reach()
        self.runs[run_id].data.tags[key] = str(value)

    def search_runs(
        self,
        experiment_ids: list[str],
        filter_string: str = "",
        run_view_type: int = 1,
        max_results: int = 1000,
    ) -> list[Any]:
        self._reach()
        # Only the one filter publish_run sends: tags.`<key>` = '<value>'
        _, key, rest = filter_string.split("`")
        value = rest.split("'")[1]
        return [r for r in self.runs.values() if r.data.tags.get(key) == value][:max_results]

    def create_run(
        self,
        experiment_id: str,
        start_time: int | None = None,
        tags: dict[str, Any] | None = None,
        run_name: str | None = None,
    ) -> Any:
        self._reach()
        run_id = self.add_run(tags, status="RUNNING")
        if self.lose_next_create:
            self.lose_next_create = False
            raise TimeoutError("simulated lost response")
        return self.runs[run_id]

    def set_terminated(self, run_id: str, status: str | None = None) -> None:
        self._reach()
        self.runs[run_id].info.status = status or "FINISHED"
