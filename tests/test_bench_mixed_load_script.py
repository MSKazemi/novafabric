"""``scripts/bench_mixed_load.py``: its checks find what they are there to find.

The load itself needs a machine of its own; here every check gets a planted fault. The
command line against real servers is ``--smoke`` (see docs/ops/mixed-load.md).
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import importlib.util
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
import yaml

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "bench_mixed_load.py"


def _bench() -> ModuleType:
    spec = importlib.util.spec_from_file_location("bench_mixed_load", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _op(marker: str, outcome: str = "ok", run_id: str = "", kind: str = "new") -> tuple[str, Any]:
    return "otlp", {
        "kind": kind, "at": 0.0, "ms": 1.0, "outcome": outcome, "marker": marker, "id": run_id,
    }


def test_what_is_stored_as_told_has_no_failure() -> None:
    ops = [
        _op("a", run_id="1"),
        _op("a", run_id="1", kind="resend"),
        _op("b", "ok", kind="wrong-token"),
        _op("c", "busy"),
        _op("d", "unknown"),
        _op("e", "unknown"),
    ]

    failures, counts, ids = _bench().compare(ops, [("1", "a", []), ("2", "d", [])])

    assert failures == {}
    assert ids == {"1"}
    assert (counts["accepted"], counts["refused"], counts["stored"]) == (1, 2, 2)
    assert (counts["unknown_outcome"], counts["unknown_outcome_stored"]) == (2, 1)


@pytest.mark.parametrize(
    ("ops", "stored", "failure"),
    [
        ([_op("a", run_id="1")], [], "accepted but not stored"),
        ([_op("a", run_id="1")], [("1", "a", []), ("2", "a", [])], "stored more than once"),
        ([_op("a", "unknown")], [("1", "a", []), ("2", "a", [])], "stored more than once"),
        ([_op("a", run_id="1")], [("2", "a", [])], "stored under another id"),
        ([_op("a", run_id="1"), _op("a", run_id="2")], [("1", "a", [])], "two ids for one run"),
        ([_op("a", kind="wrong-token")], [("1", "a", [])], "refused but stored"),
        ([_op("a", "busy")], [("1", "a", [])], "refused but stored"),
        ([], [("1", "a", [])], "stored but never sent"),
        ([_op("", "wrong:200", kind="malformed")], [], "wrong answer"),
        ([_op("a", run_id="1")], [("1", "a", ["x"])], "stored run is damaged"),
    ],
)
def test_a_difference_between_told_and_stored_is_a_failure(
    ops: Any, stored: Any, failure: str
) -> None:
    failures, _, _ = _bench().compare(ops, stored)

    assert failure in failures


def _capsule(root: Path, records: int) -> Path:
    capsule = root / "run-1"
    capsule.mkdir()
    calls = "".join(json.dumps({"tool_call_id": str(n)}) + "\n" for n in range(records)).encode()
    (capsule / "tool-calls.jsonl").write_bytes(calls)
    manifest = {
        "run_id": "run-1",
        "capture_mode": "sdk-decorator",
        "command": ["@agent:mixed-load@wl-capture-0-1"],
        "evidence_digests": {
            "tool-calls.jsonl": {"sha256": "sha256:" + hashlib.sha256(calls).hexdigest()}
        },
    }
    (capsule / "capsule.yaml").write_text(yaml.safe_dump(manifest))
    return capsule


def test_a_whole_capsule_is_read_with_its_marker(tmp_path: Path) -> None:
    bench = _bench()

    found = bench.inspect_capsule(str(_capsule(tmp_path, bench.TOOLS)))

    assert found == ("run-1", "wl-capture-0-1", [])


def test_a_capsule_that_lacks_a_record_is_a_problem(tmp_path: Path) -> None:
    bench = _bench()

    _, _, problems = bench.inspect_capsule(str(_capsule(tmp_path, bench.TOOLS - 1)))

    assert problems == [f"{bench.TOOLS - 1} of {bench.TOOLS} tool-calls"]


def test_a_changed_or_missing_file_is_a_problem(tmp_path: Path) -> None:
    bench = _bench()
    capsule = _capsule(tmp_path, bench.TOOLS)
    calls = capsule / "tool-calls.jsonl"

    calls.write_text(calls.read_text().replace('"0"', '"9"'))
    assert bench.inspect_capsule(str(capsule))[2] == ["tool-calls.jsonl differs from its digest"]
    calls.unlink()
    assert bench.inspect_capsule(str(capsule))[2] == ["unreadable: FileNotFoundError"]


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ({}, None),
        ({"manifest": None}, "no manifest"),
        ({"manifest": {"finished_at": None}}, "unfinished manifest"),
        ({"unparsed_lines": {"tool-calls.jsonl": 1}}, "a cut record"),
        ({"tool_calls": [1]}, "1 of 4 tool_calls"),
    ],
)
def test_a_reader_reports_a_half_written_run(change: dict[str, Any], problem: str | None) -> None:
    whole = {"manifest": {"finished_at": "2026-01-01T00:00:00Z"}, "tool_calls": [1, 2, 3, 4]}

    assert _bench().detail_problem(whole | change) == problem


def _event(marker: str, event_id: str) -> dict[str, Any]:
    return {"event_id": event_id, "payload": {"marker": marker}}


def test_a_second_copy_of_an_event_is_a_redelivery_not_a_second_event() -> None:
    told = [("spool", _op("a")[1]), ("spool", _op("b", "dropped")[1])]

    failures, counts = _bench().compare_spool(told, [_event("a", "1"), _event("a", "1")])

    assert failures == {}
    assert counts == {"written": 1, "dropped": 1, "stored": 1, "redelivered_copies": 1}


@pytest.mark.parametrize(
    ("outcome", "events", "failure"),
    [
        ("ok", [], "written but not stored"),
        ("ok", [_event("a", "1"), _event("a", "2")], "stored more than once"),
        ("dropped", [_event("a", "1")], "dropped but stored"),
        ("ok", [_event("a", "1"), _event("z", "2")], "stored but never written"),
    ],
)
def test_a_lost_or_doubled_spool_event_is_a_failure(
    outcome: str, events: list[dict[str, Any]], failure: str
) -> None:
    failures, _ = _bench().compare_spool([("spool", _op("a", outcome)[1])], events)

    assert list(failures) == [failure]


def test_the_refusal_statuses_are_not_errors_and_a_wrong_success_is_wrong() -> None:
    judge = _bench().judge

    assert [judge(s, (400,)) for s in (400, 429, 503, 0, 500, 200)] == [
        "ok", "busy", "busy", "unknown", "error:500", "wrong:200",
    ]


def _row(rate: float, **counts: int) -> dict[str, Any]:
    return {
        "attempted": 100, "per_second": rate, "wrong": 0, "errors": 0, "busy": 0, "dropped": 0,
    } | counts


def test_when_a_lane_gives() -> None:
    gives = _bench().gives

    assert gives(_row(10), None, 0.1) == []
    assert gives(_row(12), _row(10), 0.1) == []
    assert gives(_row(10.5), _row(10), 0.1) == [("no gain", "10/s to 10.5/s")]
    assert gives(_row(20, busy=3), _row(10), 0.1) == [("turned away", "3 of 100")]
    assert gives(_row(80), None, 0.1, offered=100) == [("behind its rate", "80/s of 100/s offered")]
    assert gives(_row(95), _row(95), 0.1, offered=100) == []


def test_the_first_bottleneck_is_the_first_step_and_its_most_telling_signal() -> None:
    bench = _bench()
    host = {
        "host_cpu_percent": 50.0,
        "pressure_percent": {},
        "groups": {"nova-serve": {"cores": 1.0, "peak_rss_mb": 1.0}},
    }
    steps = [
        {"clients": 1, "host": host, "gave": {}},
        {
            "clients": 2,
            "host": host,
            "gave": {"otlp": [("no gain", "x")], "upload": [("turned away", "3 of 9")]},
        },
        {"clients": 4, "host": host, "gave": {"capture": [("errors", "y")]}},
    ]

    first = bench.first_bottleneck(steps)

    assert (first["clients_per_lane"], first["lane"], first["signal"]) == (2, "upload", "turned away")
    assert first["also"] == ["otlp: no gain (x)"]
    assert bench.first_bottleneck(steps[:1]) is None


def test_only_new_work_that_ended_in_the_window_counts_for_the_rate() -> None:
    ops = [_op("a")[1], _op("b")[1] | {"ms": 3000.0}, _op("c", kind="resend")[1]]

    row = _bench().summarise(ops, 0.0, 2.0)

    assert (row["attempted"], row["n"], row["per_second"], row["p99_ms"]) == (3, 2, 0.5, 3000.0)


@pytest.mark.skipif(not Path("/proc/stat").exists(), reason="the script reads Linux's /proc")
def test_a_client_process_writes_events_that_are_all_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bench = _bench()
    monkeypatch.setenv("PYTHONPATH", str(SCRIPT.parents[1] / "src"))
    args = argparse.Namespace(
        smoke=False, levels=[1], seconds=1.0, repeats=1, after=1, min_gain=0.1, spool_rate=20.0,
        max_bytes=1 << 42, seed=1,
    )
    services = bench.Services(tmp_path, args)
    run = bench.Bench(tmp_path, args, services)
    run.run(("spool",))
    checks = bench.Correctness(tmp_path, args, services)
    checks.spool()

    counts = checks.counts["spool"]
    assert checks.failures == {}
    assert counts["written"] == counts["stored"] > 0
    assert [step["clients"] for step in run.steps] == [1]


def test_a_client_that_dies_ends_the_run_instead_of_being_left_out(tmp_path: Path) -> None:
    bench = _bench()
    pool = bench.ProcessClients(tmp_path / "clients.log")
    pool.add({"lane": "no-such-lane"}, bench.clean_env(tmp_path))
    begun = time.monotonic()
    try:
        with pytest.raises(bench.BenchError):
            pool.ready()
    finally:
        pool.stop()
    assert time.monotonic() - begun < 120


@pytest.mark.skipif(not Path("/proc/self/cmdline").exists(), reason="reads Linux's /proc")
def test_no_client_shows_its_key_on_its_command_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bench = _bench()
    monkeypatch.setenv("PYTHONPATH", str(SCRIPT.parents[1] / "src"))
    pool = bench.ProcessClients(tmp_path / "clients.log")
    key = "made-up-" + "workspace-key"
    try:
        pool.add(
            {"lane": "server-reads", "number": 0, "seed": 1, "port": 9, "token": key},
            bench.clean_env(tmp_path),
        )
        pool.ready()  # it has read what it needs, so it runs the script by now
        (pid,) = pool.pids()
        command = Path(f"/proc/{pid}/cmdline").read_bytes()
    finally:
        pool.stop()

    assert SCRIPT.name.encode() in command
    assert key.encode() not in command


#: The script with stand-ins for what it starts: a process of its own session and a container.
_ENDED_RUN = """
import importlib.util, signal, subprocess, sys, time
from pathlib import Path

for number in (signal.SIGTERM, signal.SIGHUP):  # whatever the test run itself ignores
    signal.signal(number, signal.SIG_DFL)
spec = importlib.util.spec_from_file_location("bench_mixed_load", sys.argv[1])
bench = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bench)
out = Path(sys.argv[2])

def start_serve(services):
    server = subprocess.Popen(["sleep", "300"], start_new_session=True)
    services.processes["nova-serve"] = server
    services.containers["postgres"] = "nf-mixed-stand-in"
    (out / "nats").mkdir()
    for name in ("postgres.env", "nats/nats.conf", "nats/hub.key"):
        (out / name).write_text("made up")
    (out / "started.tmp").write_text(str(server.pid))
    (out / "started.tmp").rename(out / "started")
    time.sleep(300)

def docker(*args, **kwargs):
    with (out / "docker.txt").open("a") as calls:
        print(*args, file=calls)
    return ""

bench.make_template = lambda out: None
bench.Services.start_serve = start_serve
bench._docker = docker
raise SystemExit(bench.main(["--out", str(out), "--smoke"]))
"""


@pytest.mark.parametrize("number", [signal.SIGTERM, signal.SIGHUP])
def test_a_run_that_is_killed_removes_what_it_started(tmp_path: Path, number: int) -> None:
    out = tmp_path / "out"
    home = tmp_path / "home"
    home.mkdir()
    env = _bench().clean_env(home, PYTHONPATH=str(SCRIPT.parents[1] / "src"))
    run = subprocess.Popen([sys.executable, "-c", _ENDED_RUN, str(SCRIPT), str(out)], env=env)
    server = 0
    try:
        deadline = time.monotonic() + 120
        while not (out / "started").exists():
            assert run.poll() is None and time.monotonic() < deadline, "the run did not start"
            time.sleep(0.05)
        server = int((out / "started").read_text())
        run.send_signal(number)

        assert run.wait(60) == 128 + number
        with pytest.raises(ProcessLookupError):
            os.kill(server, 0)
        assert (out / "docker.txt").read_text().splitlines() == ["rm -f -v nf-mixed-stand-in"]
        left = [n for n in ("postgres.env", "nats/nats.conf", "nats/hub.key") if (out / n).exists()]
        assert left == []
    finally:
        run.kill()
        run.wait()
        if server:
            with contextlib.suppress(ProcessLookupError):
                os.kill(server, signal.SIGKILL)


def test_a_run_under_nohup_goes_on_when_the_terminal_closes() -> None:
    bench = _bench()
    before = {n: signal.getsignal(n) for n in (signal.SIGTERM, signal.SIGHUP)}
    try:
        signal.signal(signal.SIGHUP, signal.SIG_IGN)  # what nohup does
        with bench.ended_by_signals():
            assert signal.getsignal(signal.SIGHUP) == signal.SIG_IGN
            with pytest.raises(SystemExit) as ended:
                signal.raise_signal(signal.SIGTERM)
            # A second signal does not cut the clean-up short.
            assert signal.getsignal(signal.SIGTERM) == signal.SIG_IGN
        assert ended.value.code == 143
        assert signal.getsignal(signal.SIGTERM) == before[signal.SIGTERM]
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)


def test_the_last_drain_is_ended_with_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bench = _bench()
    services = bench.Services(tmp_path, argparse.Namespace())
    services.spools = [tmp_path / "s0"]

    class Forwarder:
        killed = False

        def wait(self, seconds: float | None = None) -> int:
            if seconds is not None:
                raise SystemExit(143)  # the signal arrives while the drain is waited for
            return -9

        def kill(self) -> None:
            self.killed = True

    forwarder = Forwarder()
    monkeypatch.setattr(services, "_forwarder", lambda *a: forwarder)
    with pytest.raises(SystemExit):
        services.drain()
    services.stop()

    assert forwarder.killed


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["--out", "x", "--levels", "2,1"],
        ["--out", "x", "--levels", "0"],
        ["--out", "x", "--seconds", "0"],
        ["--out", "x", "--backend", "mysql"],
        ["--out", "x", "--workspaces", "1"],
    ],
)
def test_unusable_arguments_are_refused_before_anything_starts(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as refused:
        _bench().main(argv)

    assert refused.value.code == 2


def test_a_directory_with_something_in_it_is_left_alone(tmp_path: Path) -> None:
    (tmp_path / "mine").write_text("kept")

    assert _bench().main(["--out", str(tmp_path), "--smoke"]) == 3
    assert [p.name for p in tmp_path.iterdir()] == ["mine"]


# ── workspaces ──────────────────────────────────────────────────────────


class _AppHttp:
    """``Http`` of the script, answered by an app in this process."""

    def __init__(self, client: Any, key: str) -> None:
        self.client, self.key = client, key

    def request(
        self, method: str, path: str, body: bytes | None = None,
        content_type: str = "application/json", token: str | None = None,
        workspace: str | None = None,
    ) -> tuple[int, Any]:
        headers = {"Authorization": f"Bearer {token or self.key}", "Content-Type": content_type}
        if workspace is not None:
            headers["X-NovaFabric-Workspace"] = workspace
        answer = self.client.request(method, path, content=body, headers=headers)
        return answer.status_code, answer.json()


def _probe(bench: ModuleType, home: Path, monkeypatch: pytest.MonkeyPatch, enforce: bool) -> Any:
    """The outcomes of one round of the isolation lane against a real server app."""
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from novafabric.server import api_keys, workspace_store
    from novafabric.server.app import create_app
    from novafabric.server.config import (
        ApiKeysConfig,
        RateLimitClassConfig,
        RateLimitsConfig,
        ServerConfig,
    )

    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(home / "audit.jsonl"))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(home / "dash.jsonl"))
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(home / "capsules"))
    db = home / "registry.db"
    high = RateLimitClassConfig(rate=1e6, burst=10**6)
    app = create_app(ServerConfig(
        db_path=str(db),
        api_keys=ApiKeysConfig(enforce_workspace_binding=enforce),
        rate_limits=RateLimitsConfig(enabled=True, ingest=high, read=high, admin=high),
    ))
    workspace_store.ensure_default(db_path=db)
    (org,) = workspace_store.list_orgs(db_path=db)
    spaces, keys = [], []
    for slug in ("mixed-load-0", "mixed-load-1"):
        made = workspace_store.create_workspace(org["id"], slug, slug, "t", db_path=db)
        spaces.append((slug, made["id"]))
        keys.append(api_keys.create_key(
            f"svc:{slug}", ["writer"], actor="t", workspace=slug, db_path=db
        )[0])
    template = home / "template"
    template.mkdir()
    (template / "capsule.yaml").write_text(yaml.safe_dump({
        "run_id": "x", "status": "success", "command": ["true"], "exit_code": 0,
        "created_at": "2026-04-15T10:00:00+00:00", "finished_at": "2026-04-15T10:00:01+00:00",
        "duration_ms": 1000,
    }))
    spec = {
        "seed": 1, "port": 0, "template": str(template), "workspaces": spaces,
    }
    with TestClient(app, raise_server_exceptions=False) as client:
        other = bench.UploadClient(spec | {"lane": "upload", "number": 1, "token": ""})
        other.http = _AppHttp(client, keys[1])
        (stored,) = other.step()
        assert (stored["outcome"], stored["marker"]) == ("ok", "wl-upload-1-1"), stored
        probe = bench.IsolationClient(
            spec | {"lane": "isolation", "number": 0, "token": "", "workspace": 0}
        )
        probe.http = _AppHttp(client, keys[0])
        ops = [op for _ in range(1 + len(bench.FOREIGN)) for op in probe.step()]
        _, usage = _AppHttp(client, keys[1]).request("GET", "/v0/usage")
    return ops, bench.usage_shown(usage), sorted(p.name for p in (home / "capsules").glob("wl-*"))


def test_a_bound_key_is_refused_what_is_another_workspaces(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bench = _bench()

    ops, usage, stored = _probe(bench, tmp_path, monkeypatch, enforce=True)

    assert {op["kind"]: op["outcome"] for op in ops} == dict.fromkeys(
        ("own-usage", *bench.FOREIGN), "ok"
    )
    assert bench.exposures(ops) == []
    assert stored == ["wl-upload-1-1"]
    assert usage == {"mixed-load-1": 1}


def test_a_server_that_does_not_hold_keys_to_their_workspace_is_found_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bench = _bench()

    ops, _, stored = _probe(bench, tmp_path, monkeypatch, enforce=False)

    # The list, the other workspace's run and an upload in its name are all given.
    assert {op["kind"] for op in bench.exposures(ops)} >= {"list", "foreign-run", "foreign-upload"}
    assert len(stored) == 2
    failures, _, _ = bench.compare(
        [("isolation", op) for op in ops], [(name, name, []) for name in stored]
    )
    assert "wrong answer" in failures


@pytest.mark.parametrize(
    ("status", "answer", "outcome"),
    [
        (403, {"error": {"code": "workspace_binding_mismatch"}}, "ok"),
        (403, {"error": {"code": "forbidden"}}, "error:403 forbidden"),
        (403, None, "error:403 "),
        (404, {"error": {"code": "not_found"}}, "error:404"),
        (429, None, "busy"),
        (200, {}, "wrong:200"),
    ],
)
def test_only_a_refusal_for_the_binding_counts_as_one(
    status: int, answer: Any, outcome: str
) -> None:
    assert _bench().bound_refusal(status, answer) == outcome


def test_usage_of_anyone_else_is_a_wrong_answer() -> None:
    def shown(*slugs: str) -> dict[str, Any]:
        return {"workspaces": [{"workspace": s, "metrics": {"capsules_created": 1}} for s in slugs]}

    own_usage = _bench().own_usage

    assert own_usage(200, shown(), "a") == own_usage(200, shown("a"), "a") == "ok"
    assert own_usage(200, shown("a", "b"), "a") == "wrong:usage of another workspace"
    assert own_usage(200, shown("a") | {"global": {}}, "a") == "wrong:usage of the whole server"
    assert own_usage(500, None, "a") == "error:500"


def test_uploads_metered_to_the_wrong_workspace_are_a_difference() -> None:
    compare_usage = _bench().compare_usage
    stored = ["wl-upload-0-1", "wl-upload-1-1", "wl-upload-2-1", "wl-isolation-0-6"]

    assert compare_usage(stored, ["a", "b"], {"a": 2, "b": 1, "default": 0}) == (
        [], {"a": 2, "b": 1}
    )
    assert compare_usage(stored, ["a", "b"], {"a": 1, "b": 1, "default": 1})[0] == [
        "a: 1 metered, 2 stored", "default: 1 metered, 0 stored",
    ]


def _checked_workspaces(
    bench: ModuleType, out: Path, monkeypatch: pytest.MonkeyPatch, probes: list[Any]
) -> Any:
    """The checks after a run whose isolation lane did *probes*; what they ask is all right."""
    args = argparse.Namespace(smoke=True)
    services = bench.Services(out, args)
    services.server_token = "admin"
    services.workspaces = [("a", "id-a", "key-a"), ("b", "id-b", "key-b")]
    (out / "ops").mkdir()
    (out / "ops" / "isolation.0.c1r0.jsonl").write_text(
        "".join(json.dumps(op) + "\n" for op in probes)
    )

    class Server:
        def __init__(self, port: int, token: str) -> None:
            self.token = token

        def request(self, method: str, path: str) -> tuple[int, Any]:
            if path.startswith("/v0/capsules/"):
                return 403, {"error": {"code": "workspace_binding_org_scope"}}
            shown = ("a", "b") if self.token == "admin" else (self.token[-1],)
            return 200, {"workspaces": [
                {"workspace": s, "metrics": {"capsules_created": 1}} for s in shown
            ]}

        def close(self) -> None: ...

    monkeypatch.setattr(bench, "Http", Server)
    checks = bench.Correctness(out, args, services)
    checks.workspaces(["wl-upload-0-1", "wl-upload-1-1"])
    return checks


_NEVER = "workspaces: a probe that never got the answer it must get"


def test_probes_that_were_all_answered_as_they_must_be_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bench = _bench()
    kinds = ("own-usage", *bench.FOREIGN)
    # Under load some get no answer; one right answer of each kind shows that it was tried.
    probes = [_op("", outcome, kind=k)[1] for k in kinds for outcome in ("ok", "busy")]

    checks = _checked_workspaces(bench, tmp_path, monkeypatch, probes)

    assert checks.failures == {}
    assert checks.counts["workspaces"]["probes"] == {k: {"ok": 1, "busy": 1} for k in kinds}


@pytest.mark.parametrize("outcome", ["error:403 forbidden", "error:500", "busy", "unknown"])
def test_isolation_that_was_never_shown_is_a_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    bench = _bench()
    kinds = ("own-usage", *bench.FOREIGN)
    probes = [_op("", outcome, kind=kind)[1] for kind in kinds]

    checks = _checked_workspaces(bench, tmp_path, monkeypatch, probes)

    assert checks.failures == {_NEVER: [f"{kind}: 1 {outcome}" for kind in kinds]}


def test_one_kind_of_probe_without_its_refusal_or_not_tried_is_a_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bench = _bench()
    probes = [
        _op("", "error:500" if kind == "list" else "ok", kind=kind)[1]
        for kind in ("own-usage", *bench.FOREIGN)
        if kind != "foreign-upload"
    ]

    checks = _checked_workspaces(bench, tmp_path, monkeypatch, probes)

    assert checks.failures == {_NEVER: ["list: 1 error:500", "foreign-upload: not tried"]}


def test_an_exposure_ends_the_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bench = _bench()
    args = argparse.Namespace(
        smoke=True, levels=[1, 2, 4], seconds=0.1, repeats=1, after=5, min_gain=0.0,
        spool_rate=1.0, max_bytes=1 << 42, seed=1,
    )
    run = bench.Bench(tmp_path, args, bench.Services(tmp_path, args))
    leak = _op("", "wrong:200", kind="list")[1]
    host = {"host_cpu_percent": 0, "pressure_percent": {}, "groups": {}}
    monkeypatch.setattr(run, "_spec", lambda lane, number: ({}, {}))
    monkeypatch.setattr(bench, "ThreadClients", lambda: SimpleNamespace(
        add=lambda *a: None, ready=lambda: None, stop=lambda: None
    ))
    monkeypatch.setattr(run, "_window", lambda *a: (
        {"isolation": bench.summarise([leak], 0, 1)}, {"isolation": [leak]}, host
    ))

    run.run(("isolation",))

    assert [step["clients"] for step in run.steps] == [1]
    assert run.stopped == "an answer that should have been a refusal"


def test_each_workspace_has_its_own_times() -> None:
    ops = [_op("wl-upload-0-1")[1], _op("wl-upload-2-1")[1], _op("wl-upload-1-1", "error:500")[1]]

    first, second = _bench().by_workspace(ops, 2)

    assert (first["n"], first["errors"], second["n"], second["errors"]) == (2, 0, 0, 1)


@pytest.mark.parametrize("client", ["ServerReadClient", "DashboardClient"])
@pytest.mark.parametrize(
    ("answer", "outcome"), [((0, "TimeoutError"), "unknown"), ((500, "oops"), "error:500")]
)
def test_a_reader_counts_a_request_without_an_answer_and_goes_on(
    client: str, answer: tuple[int, Any], outcome: str
) -> None:
    spec = {"lane": "reads", "number": 0, "seed": 1, "port": 0, "token": ""}
    reader = getattr(_bench(), client)(spec)
    reader.http = SimpleNamespace(request=lambda *a: answer)

    assert [op["outcome"] for op in reader.step()] == [outcome]


def test_a_writing_lane_with_no_accepted_write_is_not_a_pass() -> None:
    bench = _bench()
    ops = [("capture", _op("a", "ok")[1]), ("upload", _op("b", "busy")[1])]

    assert bench.silent_lanes(ops, ("capture", "otlp", "upload")) == ["otlp", "upload"]
    # A lane that only reads has nothing to accept.
    assert bench.silent_lanes([], ("dashboard", "lineage")) == []
