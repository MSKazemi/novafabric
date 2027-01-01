"""``GET /api/runs/{run_id}/replayability`` -- the Replay workspace read surface (issue #269).

The dashboard's Replay workspace explains, per mode, what a replay would execute. It
must get the servability answer from the same classifier ``nova replay`` uses, must
never execute or write anything to answer, and must never offer to start a mode that
re-runs the workload. These tests pin all three against a real ``create_app``.

See src/novafabric/serve/routers/replay_workspace.py.
"""

from __future__ import annotations

import json
import shlex
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Iterator

import pytest
import yaml

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.replay._replayability_summary import (  # noqa: E402
    REPLAYABILITY_REF,
    assess,
    render,
)
from novafabric.serve import off_loop  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402
from novafabric.serve.introspect import iter_routes  # noqa: E402
from novafabric.serve.routers.replay_workspace import (  # noqa: E402
    DASHBOARD_STARTABLE_MODES,
    MODE_ROUTE,
)

VALID_TOKEN = "test-token-1234567890abcdef"
HEADERS = {"host": "127.0.0.1:4321"}
RUN_ID = "01KREPLAYWORKSPACE00000001"
ADAPTER_RUN_ID = "01KREPLAYWORKSPACE00000002"


def _manifest(run_id: str = RUN_ID, **overrides: object) -> dict[str, Any]:
    base: dict[str, Any] = {
        "schema_version": "0.1.0",
        "run_id": run_id,
        "created_at": "2026-11-27T10:00:00+00:00",
        "finished_at": "2026-11-27T10:00:05+00:00",
        "command": ["python", "agent.py"],
        "exit_code": 0,
        "status": "success",
        "capture_mode": "cli-wrapper",
    }
    base.update(overrides)
    return base


def _openai() -> dict[str, Any]:
    return {
        "model_call_id": "m-1",
        "gen_ai.system": "openai",
        "status": "success",
        "gen_ai.response.choices": [{"index": 0, "message": {"content": "hi"}}],
    }


def _mistral() -> dict[str, Any]:
    # A registry model host with no recorded response: not servable (ADR-0319).
    return {
        "model_call_id": "mistral-1",
        "gen_ai.system": "mistral",
        "endpoint": "https://api.mistral.ai/v1/chat/completions",
        "status": "success",
        "gen_ai.response.choices": [],
    }


def _write_capsule(base: Path, run_id: str, manifest: dict[str, Any], models: list[Any]) -> Path:
    cdir = base / run_id
    cdir.mkdir()
    (cdir / "capsule.yaml").write_text(yaml.safe_dump(manifest))
    (cdir / "model-calls.jsonl").write_text("".join(json.dumps(m) + "\n" for m in models))
    (cdir / "tool-calls.jsonl").write_text("")
    return cdir


@pytest.fixture
def capsule_dir(tmp_path: Path) -> Path:
    base = tmp_path / "runs"
    base.mkdir()
    _write_capsule(base, RUN_ID, _manifest(), [_openai(), _mistral()])
    _write_capsule(
        base,
        ADAPTER_RUN_ID,
        _manifest(ADAPTER_RUN_ID, command=["@langgraph:demo"], capture_mode="sdk-decorator"),
        [_openai()],
    )
    return base


@pytest.fixture
def client(capsule_dir: Path, tmp_path: Path) -> Iterator[TestClient]:
    app = create_app(
        token=VALID_TOKEN, capsule_dir=capsule_dir, db_path=tmp_path / "r.db", static_dir=None
    )
    with TestClient(app) as c:
        yield c


def _get(client: TestClient, run_id: str = RUN_ID) -> Any:
    return client.get(f"/api/runs/{run_id}/replayability", headers={**HEADERS, "Authorization": f"Bearer {VALID_TOKEN}"})


def _tree(root: Path) -> list[tuple[str, int]]:
    return sorted((str(p.relative_to(root)), p.stat().st_size) for p in root.rglob("*"))


class TestAuthAndLookup:
    def test_requires_token(self, client: TestClient) -> None:
        res = client.get(f"/api/runs/{RUN_ID}/replayability", headers=HEADERS)
        assert res.status_code == 401

    def test_unknown_run_is_404(self, client: TestClient) -> None:
        assert _get(client, "01KNOSUCHRUN00000000000000").status_code == 404


def test_the_view_waits_its_turn_to_parse_the_manifest(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    taken: list[str] = []
    real = off_loop.manifest_turn

    @asynccontextmanager
    async def recording(request: Any, *capsules: Path) -> AsyncIterator[bool]:
        taken.extend(capsule.name for capsule in capsules)
        async with real(request, *capsules) as large:
            yield large

    monkeypatch.setattr(off_loop, "manifest_turn", recording)

    assert _get(client).status_code == 200
    assert taken == [RUN_ID]


class TestCurrentClassification:
    def test_unservable_model_call_predicts_a_strict_refusal(self, client: TestClient) -> None:
        res = _get(client)
        assert res.status_code == 200, res.text
        body = res.json()
        current = body["current"]
        assert body["current_error"] is None
        assert current["schema"] == "novafabric.replayability/1"
        assert current["strict_mocked"] == "refuse"
        assert current["replayable"] == "partial"
        assert current["refusal"]["type"] == "ModelSurfaceNotServable"
        assert current["model_calls"]["recorded"] == 2
        assert current["model_calls"]["servable"] == 1
        assert current["model_calls"]["not_servable"] == 1
        (reason,) = current["reasons"]
        assert reason["code"] == "model_surface_not_servable"
        assert reason["refuses_strict"] is True

    def test_agrees_with_the_shared_classifier(self, client: TestClient) -> None:
        """Same predicates as ``nova replay`` -- not a second rule set."""
        expected = assess(_manifest(), [_openai(), _mistral()], []).as_dict()
        current = _get(client).json()["current"]
        for key in ("replayable", "strict_mocked", "model_calls", "tool_calls", "reexecution"):
            assert current[key] == expected[key], key

    def test_capsule_with_no_command_is_not_replayable(self, client: TestClient) -> None:
        current = _get(client, ADAPTER_RUN_ID).json()["current"]
        assert current["replayable"] == "none"
        assert current["refusal"]["type"] == "CapsuleNotReplayable"
        assert current["reexecution"]["reexecutable"] is False

    def test_a_classifier_error_is_reported_not_a_500(
        self, client: TestClient, capsule_dir: Path
    ) -> None:
        cdir = capsule_dir / RUN_ID
        (cdir / "model-calls.jsonl").unlink()
        (cdir / "model-calls.jsonl").mkdir()  # present but unusable: replay refuses it
        res = _get(client)
        assert res.status_code == 200
        body = res.json()
        assert body["current"] is None
        assert body["current_error"]


class TestRecordedSummary:
    def test_absent_for_a_capsule_written_without_one(self, client: TestClient) -> None:
        body = _get(client).json()
        assert body["recorded_state"] == "absent"
        assert body["recorded"] is None

    def test_present_is_returned_as_written(self, client: TestClient, capsule_dir: Path) -> None:
        doc = assess(_manifest(), [_openai()], [])
        (capsule_dir / RUN_ID / REPLAYABILITY_REF).write_text(render(doc))
        body = _get(client).json()
        assert body["recorded_state"] == "present"
        assert body["recorded"] == json.loads(render(doc))
        # The recorded prediction is kept apart from the current one: they differ here.
        assert body["recorded"]["replayable"] == "full"
        assert body["current"]["replayable"] == "partial"

    def test_malformed_is_invalid_not_a_500(self, client: TestClient, capsule_dir: Path) -> None:
        (capsule_dir / RUN_ID / REPLAYABILITY_REF).write_text("{not json")
        res = _get(client)
        assert res.status_code == 200
        body = res.json()
        assert body["recorded_state"] == "invalid"
        assert body["recorded"] is None
        assert body["recorded_error"]
        assert body["current"] is not None


class TestNoSideEffects:
    def test_reading_writes_nothing(self, client: TestClient, capsule_dir: Path) -> None:
        before = _tree(capsule_dir)
        assert _get(client).status_code == 200
        assert _get(client, ADAPTER_RUN_ID).status_code == 200
        assert _tree(capsule_dir) == before


class TestDashboardModes:
    def test_modes_that_run_the_workload_are_never_startable(self, client: TestClient) -> None:
        modes = _get(client).json()["dashboard_modes"]
        assert modes["mocked"] is False
        assert modes["intervention"] is False
        assert modes == dict(DASHBOARD_STARTABLE_MODES)

    def test_startable_modes_match_the_mounted_replay_routes(self, client: TestClient) -> None:
        prefix = "/api/runs/{run_id}/replay/"
        mounted = {
            info.path[len(prefix) :]
            for info in iter_routes(client.app)
            if "POST" in info.methods and info.path.startswith(prefix)
        }
        startable = {MODE_ROUTE[m] for m, ok in DASHBOARD_STARTABLE_MODES.items() if ok}
        # Every mode the workspace offers to start has a route, and every replay
        # route is accounted for: a new one (e.g. a mocked endpoint) must be
        # classified here before the dashboard can treat it as startable.
        assert mounted == startable
        assert "mocked" not in mounted and "intervention" not in mounted


class TestBoundedReads:
    def test_a_stream_over_the_bound_is_not_classified(
        self, client: TestClient, capsule_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from novafabric.serve.routers import replay_workspace

        size = (capsule_dir / RUN_ID / "model-calls.jsonl").stat().st_size
        monkeypatch.setattr(replay_workspace, "MAX_MEMBER_BYTES", size - 1)
        res = _get(client)
        assert res.status_code == 200
        body = res.json()
        # A prefix would give wrong counts: no verdict at all, and the reason says why.
        assert body["current"] is None
        assert body["current_over_limit"] == {
            "member": "model-calls.jsonl",
            "size_bytes": size,
            "max_bytes": size - 1,
        }
        assert "nothing was classified" in body["current_error"]
        assert "--dry-run" in body["current_error"]

    def test_within_the_bound_reports_no_limit(self, client: TestClient) -> None:
        assert _get(client).json()["current_over_limit"] is None

    def test_the_capsule_is_read_off_the_event_loop(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The handler is async for its reader turn; the file reads go to a worker thread."""
        import asyncio

        from novafabric.serve.routers import replay_workspace

        on_the_loop: list[bool] = []
        view = replay_workspace.replayability_view

        def spy(*args: Any, **kwargs: Any) -> Any:
            try:
                asyncio.get_running_loop()
                on_the_loop.append(True)
            except RuntimeError:
                on_the_loop.append(False)
            return view(*args, **kwargs)

        monkeypatch.setattr(replay_workspace, "replayability_view", spy)
        assert _get(client).status_code == 200
        assert on_the_loop == [False]


class TestModeAccess:
    def test_reports_each_startable_routes_scope(self) -> None:
        from novafabric.serve.authz import Scope
        from novafabric.serve.routers.replay_workspace import mode_access

        read = {m: a.model_dump() for m, a in mode_access(Scope.read).items()}
        assert set(read) == {m for m, ok in DASHBOARD_STARTABLE_MODES.items() if ok}
        assert read["forensic"] == {
            "required_scope": "admin",
            "held_scope": "read",
            "permitted": False,
        }
        assert read["dry_run"]["required_scope"] == "operate"
        assert not any(a["permitted"] for a in read.values())
        admin = mode_access(Scope.admin)
        assert all(a.permitted for a in admin.values())
        assert not any(a.permitted for a in mode_access(None).values())

    def test_the_shared_token_may_start_every_startable_mode(self, client: TestClient) -> None:
        access = _get(client).json()["mode_access"]
        assert access and all(a["permitted"] for a in access.values())
        assert "mocked" not in access and "intervention" not in access


# ── recorded replay results: outcome provenance (issue #269, second slice) ───────

REPLAY_ID = "01KREPLAYRESULT00000000001"


def _replay_result(run_id: str = RUN_ID, **overrides: object) -> dict[str, Any]:
    """A mocked ``replay_result.yaml`` as ``ReplayEngine`` writes it."""
    base: dict[str, Any] = {
        "schema_version": "0.1.0",
        "replay_id": REPLAY_ID,
        "replay_of_run_id": run_id,
        "mode": "mocked",
        "status": "success",
        "start_time": "2026-12-01T10:00:00+00:00",
        "end_time": "2026-12-01T10:00:02+00:00",
        "duration_ms": 2000,
        "policy_flags_used": [],
        "env_warnings": [],
        "model_calls_mocked": 1,
        "tool_calls_mocked": 1,
        "tool_calls_live": 1,
        "exit_code": 0,
        "replay_contract": {
            "model_calls_live": 1,
            "tool_calls_not_interceptable": 2,
            "child_processes_unobserved": 0,
            "network_connections_live": 3,
        },
        "fidelity": {
            "verdict": "diverged",
            "normalization": "volatile-ids/1",
            "checks": [
                {"name": "exit_code", "equal": True, "recorded": 0, "replayed": 0},
                {"name": "live_calls", "equal": False, "recorded": 0, "replayed": 2},
            ],
        },
        "replay_capsule_ref": "capsule.yaml",
    }
    base.update(overrides)
    return base


_SECRET_PROMPT = "PROMPT-TEXT-MUST-NOT-LEAVE-THE-CAPSULE"


def _write_replay(
    root: Path,
    result: dict[str, Any],
    *,
    name: str = REPLAY_ID,
    replay_mode: str | None = "mocked",
    models: list[Any] | None = None,
    tools: list[Any] | None = None,
) -> Path:
    rdir = root / name
    rdir.mkdir(parents=True)
    (rdir / "replay_result.yaml").write_text(yaml.safe_dump(result))
    if replay_mode is not None:
        (rdir / "capsule.yaml").write_text(
            yaml.safe_dump({"run_id": name, "replay_mode": replay_mode})
        )
        served_model = {
            "model_call_id": "m-1",
            "gen_ai.system": "openai",
            "gen_ai.request.model": "gpt-4o-mini",
            "gen_ai.request.messages": [{"role": "user", "content": _SECRET_PROMPT}],
            "status": "success",
        }
        live_model = {
            "model_call_id": "m-live",
            "gen_ai.system": "mistral",
            "extensions": {
                "io.novafabric.replay_placeholder": "live",
                "io.novafabric.replay_surface": "httpx",
            },
        }
        served_tool = {
            "tool_call_id": "t-1",
            "tool_name": "search",
            "arguments": {"q": _SECRET_PROMPT},
            "mutation_class": "read",
        }
        refused_tool = {
            "tool_call_id": "t-2",
            "tool_name": "delete_file",
            "mutation_class": "destructive",
            "status": "denied",
            "extensions": {
                "io.novafabric.replay_placeholder": "refused",
                "io.novafabric.replay_surface": "mcp",
            },
        }
        model_rows = [served_model, live_model] if models is None else models
        tool_rows = [served_tool, refused_tool] if tools is None else tools
        (rdir / "model-calls.jsonl").write_text("".join(json.dumps(m) + "\n" for m in model_rows))
        (rdir / "tool-calls.jsonl").write_text("".join(json.dumps(t) + "\n" for t in tool_rows))
    return rdir


@pytest.fixture
def replays_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    from novafabric.serve.routers import replay_workspace

    root = tmp_path / "replays"
    root.mkdir()
    monkeypatch.setattr(replay_workspace, "replays_root", lambda: root)
    return root


class TestRecordedReplays:
    def test_none_recorded_is_an_empty_list(self, client: TestClient, replays_root: Path) -> None:
        body = _get(client).json()
        assert body["recorded_replays"] == []
        assert body["recorded_replays_not_listed"] == 0
        assert body["recorded_replays_error"] is None

    def test_an_unobserved_network_has_no_network_counter(
        self, client: TestClient, replays_root: Path
    ) -> None:
        # The result carries zeros beside network_observed: false; shown, they
        # would read as "0 observed".
        _write_replay(replays_root, _replay_result(replay_contract={
            "network_observed": False,
            "network_connections_live": 0,
            "network_connections_unserved": 0,
            "model_calls_live": 0,
        }))
        (replay,) = _get(client).json()["recorded_replays"]
        assert "network_connections_live" not in replay["counts"]
        assert "network_connections_unserved" not in replay["counts"]
        assert replay["counts"]["model_calls_live"] == 0

    def test_an_observed_network_keeps_its_zero(
        self, client: TestClient, replays_root: Path
    ) -> None:
        _write_replay(replays_root, _replay_result(replay_contract={
            "network_observed": True, "network_connections_live": 0,
        }))
        (replay,) = _get(client).json()["recorded_replays"]
        assert replay["counts"]["network_connections_live"] == 0

    def test_a_mocked_result_carries_its_verdict_counts_and_per_call_provenance(
        self, client: TestClient, replays_root: Path
    ) -> None:
        rdir = _write_replay(replays_root, _replay_result())
        (replay,) = _get(client).json()["recorded_replays"]
        assert replay["replay_id"] == REPLAY_ID
        assert replay["replay_dir"] == str(rdir)
        assert replay["mode"] == "mocked"
        assert replay["status"] == "success"
        # The verdict is the recorded block, verbatim -- not recomputed.
        assert replay["fidelity"] == _replay_result()["fidelity"]
        assert replay["counts"]["model_calls_mocked"] == 1
        assert replay["counts"]["model_calls_live"] == 1
        assert replay["counts"]["tool_calls_not_interceptable"] == 2
        assert replay["counts"]["network_connections_live"] == 3
        assert "model_calls_not_servable" not in replay["counts"]  # absent stays absent
        assert replay["calls_state"] == "present"
        rows = {(c["stream"], c["call_id"]): c for c in replay["calls"]}
        assert rows[("model", "m-1")]["provenance"] == "served"
        assert rows[("model", "m-1")]["name"] == "gpt-4o-mini"
        assert rows[("model", "m-live")]["provenance"] == "live"
        assert rows[("model", "m-live")]["surface"] == "httpx"
        assert rows[("tool", "t-1")]["provenance"] == "served"
        assert rows[("tool", "t-2")]["provenance"] == "refused"
        assert rows[("tool", "t-2")]["mutation_class"] == "destructive"

    def test_no_request_response_or_argument_is_returned(
        self, client: TestClient, replays_root: Path
    ) -> None:
        _write_replay(replays_root, _replay_result())
        res = _get(client)
        assert _SECRET_PROMPT not in res.text

    def test_a_not_compared_verdict_is_never_upgraded(
        self, client: TestClient, replays_root: Path
    ) -> None:
        fidelity = {
            "verdict": "not_compared",
            "normalization": "none",
            "checks": [{"name": "exit_code", "equal": None, "recorded": None, "replayed": 0}],
        }
        _write_replay(replays_root, _replay_result(fidelity=fidelity))
        (replay,) = _get(client).json()["recorded_replays"]
        assert replay["fidelity"]["verdict"] == "not_compared"

    def test_a_stored_faithful_verdict_is_listed_with_its_coverage(
        self, client: TestClient, replays_root: Path
    ) -> None:
        """Recorded before the coverage decided the verdict: kept, and said beside it."""
        fidelity = {"verdict": "faithful", "checks": [{"name": "exit_code", "equal": True}]}
        contract = {
            "network_observation_coverage": "partial", "network_observation_gaps": ["grpc"],
        }
        _write_replay(replays_root, _replay_result(fidelity=fidelity, replay_contract=contract))
        (replay,) = _get(client).json()["recorded_replays"]
        assert replay["fidelity"] == fidelity
        assert replay["network_observation_coverage"] == "partial"
        assert replay["network_observation_gaps"] == ["grpc"]

    def test_a_result_that_records_no_coverage_lists_none(
        self, client: TestClient, replays_root: Path
    ) -> None:
        contract = {"network_observation_gaps": "not a list"}
        _write_replay(replays_root, _replay_result(replay_contract=contract))
        (replay,) = _get(client).json()["recorded_replays"]
        assert replay["network_observation_coverage"] is None
        assert replay["network_observation_gaps"] == []

    def test_a_result_without_a_verdict_has_none(
        self, client: TestClient, replays_root: Path
    ) -> None:
        result = _replay_result(mode="forensic")
        del result["fidelity"]
        _write_replay(replays_root, result, replay_mode=None)
        (replay,) = _get(client).json()["recorded_replays"]
        assert replay["fidelity"] is None
        assert replay["calls_state"] == "absent"
        assert replay["calls"] == []

    def test_an_intervention_capsule_gives_no_per_call_provenance(
        self, client: TestClient, replays_root: Path
    ) -> None:
        _write_replay(replays_root, _replay_result(mode="intervention"), replay_mode="intervention")
        (replay,) = _get(client).json()["recorded_replays"]
        assert replay["calls_state"] == "absent"

    def test_another_runs_replay_is_not_listed(
        self, client: TestClient, replays_root: Path
    ) -> None:
        _write_replay(replays_root, _replay_result(run_id=ADAPTER_RUN_ID))
        assert _get(client).json()["recorded_replays"] == []
        (other,) = _get(client, ADAPTER_RUN_ID).json()["recorded_replays"]
        assert other["replay_id"] == REPLAY_ID

    def test_a_replay_beside_the_capsule_is_found(
        self, client: TestClient, capsule_dir: Path, replays_root: Path
    ) -> None:
        """The dashboard's own replay routes write into the capsule's parent directory."""
        _write_replay(capsule_dir, _replay_result(mode="forensic"), replay_mode=None)
        (replay,) = _get(client).json()["recorded_replays"]
        assert replay["mode"] == "forensic"

    def test_newest_first_and_bounded(
        self, client: TestClient, replays_root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from novafabric.serve.routers import replay_workspace

        monkeypatch.setattr(replay_workspace, "MAX_LISTED_REPLAYS", 2)
        for i in range(3):
            _write_replay(
                replays_root,
                _replay_result(replay_id=f"R{i}", start_time=f"2026-12-0{i + 1}T00:00:00+00:00"),
                name=f"R{i}",
            )
        body = _get(client).json()
        assert [r["replay_id"] for r in body["recorded_replays"]] == ["R2", "R1"]
        assert body["recorded_replays_not_listed"] == 1

    def test_call_rows_are_bounded_and_counted(
        self, client: TestClient, replays_root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from novafabric.serve.routers import replay_workspace

        monkeypatch.setattr(replay_workspace, "MAX_CALL_ROWS", 3)
        _write_replay(replays_root, _replay_result())  # 4 calls
        (replay,) = _get(client).json()["recorded_replays"]
        assert len(replay["calls"]) == 3
        assert replay["calls_not_listed"] == 1

    def test_an_oversized_call_stream_lists_no_call(
        self, client: TestClient, replays_root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from novafabric.serve.routers import replay_workspace

        rdir = _write_replay(replays_root, _replay_result())
        size = (rdir / "model-calls.jsonl").stat().st_size
        monkeypatch.setattr(replay_workspace, "MAX_REPLAY_STREAM_BYTES", size - 1)
        (replay,) = _get(client).json()["recorded_replays"]
        # A prefix would misstate provenance: no rows at all, and the reason says why.
        assert replay["calls_state"] == "over_limit"
        assert replay["calls"] == []
        assert "model-calls.jsonl" in replay["calls_error"]
        assert replay["fidelity"]["verdict"] == "diverged"

    def test_malformed_and_linked_results_are_skipped_not_a_500(
        self, client: TestClient, replays_root: Path, tmp_path: Path
    ) -> None:
        bad = replays_root / "01KBAD"
        bad.mkdir()
        (bad / "replay_result.yaml").write_text(f"replay_of_run_id: {RUN_ID}\n: : [unclosed")
        outside = tmp_path / "outside"
        _write_replay(outside, _replay_result())
        (replays_root / "01KLINK").symlink_to(outside / REPLAY_ID)
        res = _get(client)
        assert res.status_code == 200
        assert res.json()["recorded_replays"] == []

    def test_a_linked_call_stream_is_not_followed(
        self, client: TestClient, replays_root: Path
    ) -> None:
        rdir = _write_replay(replays_root, _replay_result())
        (rdir / "tool-calls.jsonl").unlink()
        (rdir / "tool-calls.jsonl").symlink_to(rdir / "model-calls.jsonl")
        (replay,) = _get(client).json()["recorded_replays"]
        assert replay["calls_state"] == "present"
        assert {c["stream"] for c in replay["calls"]} == {"model"}

    def test_a_malformed_replay_capsule_is_invalid_not_a_500(
        self, client: TestClient, replays_root: Path
    ) -> None:
        rdir = _write_replay(replays_root, _replay_result())
        (rdir / "capsule.yaml").write_text("replay_mode: [unclosed")
        res = _get(client)
        assert res.status_code == 200
        (replay,) = res.json()["recorded_replays"]
        assert replay["calls_state"] == "invalid"
        assert replay["calls_error"]
        assert replay["fidelity"]["verdict"] == "diverged"

    def test_reading_replays_writes_nothing(
        self, client: TestClient, replays_root: Path, capsule_dir: Path
    ) -> None:
        _write_replay(replays_root, _replay_result())
        before = (_tree(replays_root), _tree(capsule_dir))
        assert _get(client).status_code == 200
        assert (_tree(replays_root), _tree(capsule_dir)) == before


class TestRecordedReplayScanBounds:
    def test_directories_past_the_scan_bound_are_counted_not_dropped(
        self, client: TestClient, replays_root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from novafabric.serve.routers import replay_workspace

        monkeypatch.setattr(replay_workspace, "MAX_SCANNED_DIRS", 1)
        # The older name sorts after the newer one and is past the bound.
        _write_replay(replays_root, _replay_result(replay_id="01KOLD"), name="01KOLD")
        (replays_root / "01KZZNEWER").mkdir()
        body = _get(client).json()
        assert body["recorded_replays"] == []
        # replays root: 1 not scanned; the capsule directory's parent: 2 capsules, 1 not scanned.
        assert body["recorded_replays_dirs_not_scanned"] == 2

    def test_nothing_past_the_bound_reports_zero(
        self, client: TestClient, replays_root: Path
    ) -> None:
        _write_replay(replays_root, _replay_result())
        assert _get(client).json()["recorded_replays_dirs_not_scanned"] == 0

    def test_a_result_not_in_its_replay_id_directory_is_not_listed(
        self, client: TestClient, replays_root: Path
    ) -> None:
        """A ``replay_result.yaml`` inside some other directory (a capsule) is not a replay."""
        _write_replay(replays_root, _replay_result(), name="01KSOMECAPSULE")
        assert _get(client).json()["recorded_replays"] == []

    def test_a_large_result_naming_another_run_in_its_tail_is_skipped(
        self, client: TestClient, replays_root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from novafabric.serve.routers import replay_workspace

        monkeypatch.setattr(replay_workspace, "RESULT_TAIL_BYTES", 64)
        # The run id appears early (an env warning) but the result is another run's.
        other = _replay_result(
            run_id=ADAPTER_RUN_ID, env_warnings=[{"key": "x", "message": RUN_ID}]
        )
        _write_replay(replays_root, other)
        assert _get(client).json()["recorded_replays"] == []

    def test_a_large_result_of_this_run_is_read_whole(
        self, client: TestClient, replays_root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from novafabric.serve.routers import replay_workspace

        monkeypatch.setattr(replay_workspace, "RESULT_TAIL_BYTES", 64)
        _write_replay(replays_root, _replay_result())
        (replay,) = _get(client).json()["recorded_replays"]
        assert replay["fidelity"]["verdict"] == "diverged"

    def test_a_result_with_the_key_outside_the_tail_falls_back_to_a_full_read(
        self, client: TestClient, replays_root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from novafabric.serve.routers import replay_workspace

        monkeypatch.setattr(replay_workspace, "RESULT_TAIL_BYTES", 64)
        rdir = _write_replay(replays_root, _replay_result())
        # Unsorted keys: replay_of_run_id first, a long tail after it.
        doc = {"replay_of_run_id": RUN_ID, **_replay_result(), "zz_padding": "p" * 500}
        (rdir / "replay_result.yaml").write_text(yaml.safe_dump(doc, sort_keys=False))
        (replay,) = _get(client).json()["recorded_replays"]
        assert replay["replay_id"] == REPLAY_ID

    def test_an_oversized_result_is_skipped_not_a_500(
        self, client: TestClient, replays_root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from novafabric.serve.routers import replay_workspace

        rdir = _write_replay(replays_root, _replay_result())
        size = (rdir / "replay_result.yaml").stat().st_size
        monkeypatch.setattr(replay_workspace, "MAX_RESULT_BYTES", size - 1)
        res = _get(client)
        assert res.status_code == 200
        assert res.json()["recorded_replays"] == []


def _openable_replay(root: Path, **result: object) -> Path:
    """A replay capsule as ``nova replay`` writes it: it names itself and its run."""
    rdir = _write_replay(root, _replay_result(**result))
    (rdir / "capsule.yaml").write_text(yaml.safe_dump(_replay_manifest()))
    return rdir


def _replay_manifest(**overrides: object) -> dict[str, Any]:
    return _manifest(REPLAY_ID, replay_mode="mocked", replay_of_run_id=RUN_ID, **overrides)


def _authed(client: TestClient, url: str) -> Any:
    return client.get(url, headers={**HEADERS, "Authorization": f"Bearer {VALID_TOKEN}"})


_DIFF_URL = f"/api/diff?run_a={RUN_ID}&run_b={REPLAY_ID}"


class TestCompareWithReplay:
    """The replay result says whether the comparison opens, and ``/api/diff`` agrees."""

    @staticmethod
    def _comparison(client: TestClient) -> dict[str, Any]:
        (replay,) = _get(client).json()["recorded_replays"]
        comparison: dict[str, Any] = replay["comparison"]
        return comparison

    def test_a_replay_outside_the_capsule_store_opens(
        self, client: TestClient, replays_root: Path
    ) -> None:
        _openable_replay(replays_root)
        assert self._comparison(client) == {"state": "available", "reason": None}
        diff = _authed(client, _DIFF_URL)
        assert diff.status_code == 200
        assert (diff.json()["run_a_id"], diff.json()["run_b_id"]) == (RUN_ID, REPLAY_ID)
        assert _authed(client, _DIFF_URL.replace("/api/diff?", "/api/diff?limit=1&")).is_success
        records = _authed(client, f"/api/runs/{REPLAY_ID}")
        assert records.status_code == 200
        assert records.json()["manifest"]["replay_of_run_id"] == RUN_ID

    def test_a_replay_is_not_a_run_of_the_store(
        self, client: TestClient, replays_root: Path
    ) -> None:
        rdir = _openable_replay(replays_root)
        res = client.delete(
            f"/api/runs/{REPLAY_ID}",
            headers={**HEADERS, "Authorization": f"Bearer {VALID_TOKEN}"},
        )
        assert res.status_code == 404
        assert (rdir / "capsule.yaml").is_file()
        listed = _authed(client, "/api/runs").json()["runs"]
        assert REPLAY_ID not in {row["run_id"] for row in listed}

    @pytest.mark.parametrize(
        ("result", "said"),
        [
            ({"status": "aborted"}, "refused"),
            ({"status": "failure"}, "failed"),
            ({"status": "dry_run"}, "dry run"),
            ({"mode": "forensic"}, "a forensic replay does not run the command again"),
            ({"status": "success"}, "still being written, was removed"),
        ],
    )
    def test_without_a_replay_capsule_the_reason_is_said(
        self, client: TestClient, replays_root: Path, result: dict[str, Any], said: str
    ) -> None:
        _write_replay(replays_root, _replay_result(**result), replay_mode=None)
        comparison = self._comparison(client)
        assert comparison["state"] == "no_capsule"
        assert said in comparison["reason"]
        assert _authed(client, _DIFF_URL).status_code == 404

    @pytest.mark.parametrize(
        "manifest",
        [
            "not: [closed",
            yaml.safe_dump(_replay_manifest() | {"run_id": "another"}),
            yaml.safe_dump(_replay_manifest() | {"replay_of_run_id": "no-such-run"}),
            yaml.safe_dump(_replay_manifest() | {"replay_mode": None}),
        ],
        ids=["damaged", "other-id", "other-run", "not-a-replay"],
    )
    def test_a_capsule_the_server_cannot_open_is_said_and_not_opened(
        self, client: TestClient, replays_root: Path, manifest: str
    ) -> None:
        rdir = _openable_replay(replays_root)
        (rdir / "capsule.yaml").write_text(manifest)
        comparison = self._comparison(client)
        assert comparison["state"] == "not_openable"
        assert "damaged, or is outside" in comparison["reason"]
        assert str(rdir) not in comparison["reason"]
        assert _authed(client, _DIFF_URL).status_code == 404
        assert _authed(client, f"/api/runs/{REPLAY_ID}").status_code == 404

    def test_a_replay_capsule_holding_a_link_is_refused(
        self, client: TestClient, replays_root: Path, tmp_path: Path
    ) -> None:
        rdir = _openable_replay(replays_root)
        (rdir / "trace.jsonl").symlink_to(tmp_path / "elsewhere")
        comparison = self._comparison(client)
        assert comparison["state"] == "not_openable"
        assert "link" in comparison["reason"]
        assert _authed(client, _DIFF_URL).status_code == 403

    def test_a_linked_replay_directory_is_not_followed(
        self, client: TestClient, replays_root: Path, tmp_path: Path
    ) -> None:
        rdir = _openable_replay(replays_root)
        rdir.rename(tmp_path / "moved")
        rdir.symlink_to(tmp_path / "moved")
        assert _authed(client, _DIFF_URL).status_code == 404

    @pytest.mark.parametrize("refusal", ["too large", "busy"])
    def test_a_refusal_names_a_replay_by_path_to_admin_only(
        self, capsule_dir: Path, tmp_path: Path, replays_root: Path,
        monkeypatch: pytest.MonkeyPatch, refusal: str,
    ) -> None:
        """``nova diff`` does not find a replay by its id."""
        from novafabric.serve import token_store
        from novafabric.serve.diff_slots import DiffSlots

        rdir = _openable_replay(replays_root)
        secret = "issued-read-" + "token-abcdefghijklmnop"
        token_store.issue("reader", secret, "read")
        if refusal == "busy":
            take = DiffSlots.take  # also limits the reports being sent, by its own number
            monkeypatch.setattr(
                DiffSlots, "take", lambda self, limit: None if limit == 1 else take(self, limit)
            )
        app = create_app(
            token=VALID_TOKEN, capsule_dir=capsule_dir, db_path=tmp_path / "r.db",
            static_dir=None, max_diff_bytes=1, max_diff_concurrency=1,
        )
        with TestClient(app) as client:
            admin = _authed(client, _DIFF_URL)
            read = client.get(
                _DIFF_URL, headers={**HEADERS, "Authorization": f"Bearer {secret}"}
            )
            two_runs = _authed(client, f"/api/diff?run_a={RUN_ID}&run_b={RUN_ID}")
        assert admin.status_code == read.status_code == (503 if refusal == "busy" else 413)
        assert f"`nova diff {RUN_ID} {shlex.quote(str(rdir))}`" in admin.json()["detail"]
        shown = read.json()["detail"]
        assert f"`nova diff {RUN_ID} <path of {REPLAY_ID}>`" in shown
        assert "`replays` under NOVAFABRIC_HOME" in shown
        assert str(tmp_path) not in shown
        assert f"`nova diff {RUN_ID} {RUN_ID}`" in two_runs.json()["detail"]
        assert "replay" not in two_runs.json()["detail"]

    def test_a_missing_original_is_the_run_that_is_named(
        self, client: TestClient, replays_root: Path, capsule_dir: Path
    ) -> None:
        _openable_replay(replays_root)
        (capsule_dir / RUN_ID).rename(capsule_dir.parent / "gone")
        for url in (_DIFF_URL, f"/api/diff?run_a={REPLAY_ID}&run_b={RUN_ID}"):
            res = _authed(client, url)
            assert res.status_code == 404
            assert res.json()["detail"] == f"run not found: {RUN_ID}"


class TestRunTextByScope:
    """Below ``admin`` a recorded replay shows none of the run's own text.

    The rule is the one of the console read ``jobs.status``.
    """

    TEXT = "the patient in bed four"

    def _result(self) -> dict[str, Any]:
        return _replay_result(
            divergence_reason=f"output differs: {self.TEXT}",
            fidelity={
                "verdict": "diverged",
                "normalization": "volatile-ids/1",
                "checks": [{"name": "exit_code", "equal": False, "detail": self.TEXT}],
            },
        )

    def test_a_read_token_gets_the_verdict_without_the_text(
        self,
        client: TestClient,
        replays_root: Path,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from novafabric.serve import token_store

        monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
        secret = "issued-read-" + "k" * 20
        token_store.issue("reader", secret, "read")
        _write_replay(replays_root, self._result())
        res = client.get(
            f"/api/runs/{RUN_ID}/replayability",
            headers={**HEADERS, "Authorization": f"Bearer {secret}"},
        )
        assert res.status_code == 200, res.text
        assert self.TEXT not in res.text
        (replay,) = res.json()["recorded_replays"]
        assert replay["divergence_reason"] == "[REDACTED]"
        assert replay["fidelity"]["verdict"] == "diverged"
        assert replay["fidelity"]["normalization"] == "volatile-ids/1"
        assert replay["fidelity"]["checks"] == [
            {"name": "exit_code", "equal": False, "detail": "[REDACTED]"}
        ]

    def test_an_admin_token_gets_the_text(
        self, client: TestClient, replays_root: Path
    ) -> None:
        _write_replay(replays_root, self._result())
        (replay,) = _get(client).json()["recorded_replays"]
        assert replay["divergence_reason"] == f"output differs: {self.TEXT}"
        assert replay["fidelity"] == self._result()["fidelity"]
