"""MLflow run against capsule: same, different, missing and not readable stay apart."""

from __future__ import annotations

import contextlib
import json
import os
import socket
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.cli.evidence import evidence_app
from novafabric.interop.mlflow_compare import RunComparison, compare_run
from novafabric.interop.mlflow_link import MlflowLinkError, link_run

RUN = "a" * 32
CAPSULE_RUN_ID = "01HZY0000000000000000000AA"
SHA = "0123456789abcdef0123456789abcdef01234567"
SECRET = "pass" + "word-in-uri"
URI = f"https://user:{SECRET}@mlflow.example:5000/team"


class NotThere(Exception):
    error_code = "RESOURCE_DOES_NOT_EXIST"


def _span(span_id: str, kind: str | None, parent: str | None = None) -> Any:
    return SimpleNamespace(span_id=span_id, span_type=kind, parent_id=parent)


def _trace(trace_id: str, *spans: Any, state: str = "OK", recorded: int | None = None) -> Any:
    count = len(spans) if recorded is None else recorded
    stats = {"mlflow.trace.sizeStats": json.dumps({"num_spans": count})}
    return SimpleNamespace(
        info=SimpleNamespace(trace_id=trace_id, state=state, trace_metadata=stats),
        data=SimpleNamespace(spans=list(spans)),
    )


def _uncounted(metadata: dict[str, str]) -> Any:
    trace = _trace("t8")
    trace.info.trace_metadata = metadata
    return trace


class Page(list):  # type: ignore[type-arg]
    token: str | None = None


class Mlflow:
    """The client methods, with MLflow's habit of leaving unloadable traces out."""

    def __init__(self, capsule: Path) -> None:
        self.tracking_uri = URI
        self.experiments = ["7"]
        self.elsewhere: list[Any] = []  # traces of the run in experiment 8
        self.tags = {
            "novafabric.capsule.run_id": CAPSULE_RUN_ID,
            "novafabric.capsule.digest": link_run(capsule, RUN).capsule_digest,
            "mlflow.source.git.commit": SHA,
        }
        self.status, self.stage, self.run_id = "FINISHED", "active", RUN
        self.traces = [
            _trace("t1", _span("1", "AGENT"), _span("2", "CHAT_MODEL", "1"), recorded=2),
            _trace("t2", _span("1", "LLM"), _span("2", "CHAT_MODEL", "1"), _span("3", "TOOL")),
        ]
        self.unloadable: set[str] = set()
        self.run_error: Exception | None = None
        self.trace_error: Exception | None = None
        self.endless = False

    def get_run(self, run_id: str) -> Any:
        if self.run_error:
            raise self.run_error
        return SimpleNamespace(
            data=SimpleNamespace(tags=dict(self.tags)),
            info=SimpleNamespace(
                run_id=self.run_id, status=self.status, lifecycle_stage=self.stage,
                experiment_id="7",
            ),
        )

    def search_experiments(self, **options: Any) -> Any:
        assert options["view_type"] == 3  # deleted ones too
        return Page(SimpleNamespace(experiment_id=e) for e in self.experiments)

    def search_traces(self, *, locations: list[str], run_id: str, **options: Any) -> Any:
        # Keywords only: MLflow 3.19.0 fails on a run id with ``experiment_ids``.
        assert run_id == RUN and locations == self.experiments
        if self.trace_error:
            raise self.trace_error
        # One trace per page, to exercise the paging.
        at = int(options["page_token"] or 0)
        traces = self.traces + (self.elsewhere if "8" in locations else [])
        page = Page(traces[at : at + 1])
        if at + 1 < len(traces) or self.endless:
            page.token = "0" if self.endless else str(at + 1)
        if options["include_spans"]:
            page[:] = [t for t in page if t.info.trace_id not in self.unloadable]
        return page


def _write(capsule: Path, **changes: Any) -> None:
    manifest = {
        "run_id": CAPSULE_RUN_ID, "status": "success", "tool_call_count": 1,
        "git": {"commit_sha": SHA[:12], "branch": "main", "dirty": False}, **changes,
    }
    (capsule / "capsule.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")


def _calls(capsule: Path, stream: str, count: int) -> None:
    key = "model_call_id" if stream == "model-calls.jsonl" else "tool_call_id"
    text = "".join(json.dumps({key: f"c{n}"}) + "\n" for n in range(count))
    (capsule / stream).write_text(text, encoding="utf-8")


@pytest.fixture
def capsule(tmp_path: Path) -> Path:
    directory = tmp_path / CAPSULE_RUN_ID
    directory.mkdir()
    _write(directory)
    _calls(directory, "model-calls.jsonl", 2)
    _calls(directory, "tool-calls.jsonl", 1)
    return directory


def _items(report: RunComparison) -> dict[str, Any]:
    return {item.item: item for item in report.items}


def test_two_sides_that_agree(capsule: Path) -> None:
    before = {p.name: p.read_bytes() for p in capsule.iterdir()}
    report = compare_run(capsule, RUN, client=Mlflow(capsule))
    assert {i.state for i in report.items} == {"same"}, report
    assert _items(report)["model_calls"].mlflow == 2  # the wrapped client call counts once
    assert (report.mlflow_run, report.mlflow_traces, report.mlflow_untyped_spans) == ("found", 2, 0)
    assert {p.name: p.read_bytes() for p in capsule.iterdir()} == before
    assert "complete" not in report.model_dump_json()


@pytest.mark.parametrize("mode", [["x"], {"a": 1}, 3], ids=["list", "object", "number"])
def test_a_capture_mode_that_is_no_text_still_gives_a_report(capsule: Path, mode: Any) -> None:
    client = Mlflow(capsule)
    _write(capsule, capture_mode=mode)
    client.tags["novafabric.capsule.digest"] = link_run(capsule, RUN).capsule_digest

    report = compare_run(capsule, RUN, client=client)

    assert {i.state for i in report.items} == {"same"}, report


def test_differences_carry_both_values(capsule: Path) -> None:
    client = Mlflow(capsule)
    client.tags.update({
        "novafabric.capsule.run_id": "other", "novafabric.capsule.digest": "sha256:0",
        "mlflow.source.git.commit": "f" * 40,
    })
    client.status = "KILLED"
    client.traces.pop()
    client.traces.append(_trace("t9", _span("1", "TOOL"), _span("2", "TOOL"), _span("3", None)))
    report = compare_run(capsule, RUN, client=client)
    assert {i.state for i in report.items} == {"different"}, report
    tools = _items(report)["tool_calls"]
    assert (tools.capsule, tools.mlflow, tools.sides) == (1, 2, ())
    assert report.mlflow_untyped_spans == 1


def test_a_side_that_holds_nothing_is_missing(capsule: Path) -> None:
    client = Mlflow(capsule)
    client.tags, client.traces = {}, []
    items = _items(compare_run(capsule, RUN, client=client))
    outcome = items.pop("outcome")
    assert outcome.state == "same"
    assert {(i.state, i.sides) for i in items.values()} == {("missing", ("mlflow",))}

    _write(capsule, git=None, tool_call_count=0)
    (capsule / "tool-calls.jsonl").unlink()
    items = _items(compare_run(capsule, RUN, client=client))
    # No event on either side is not reported as agreement.
    for name in ("git_commit", "tool_calls"):
        assert (items[name].state, items[name].sides) == ("missing", ("capsule", "mlflow"))

    client = Mlflow(capsule)
    items = _items(compare_run(capsule, RUN, client=client))
    assert (items["tool_calls"].state, items["tool_calls"].sides) == ("missing", ("capsule",))


@pytest.mark.parametrize(
    ("error", "state", "run"),
    [
        (NotThere("no"), "missing", "not_found"),
        (ConnectionError(f"no route to {URI}"), "not_readable", "unreachable"),
        (RuntimeError(f"failed with error code 401 != 200 {URI}"), "not_readable", "unauthorized"),
        (ValueError(URI), "not_readable", "unavailable"),
    ],
)
def test_a_run_that_is_not_there_is_not_a_run_that_cannot_be_read(
    capsule: Path, caplog: pytest.LogCaptureFixture, error: Exception, state: str, run: str
) -> None:
    client = Mlflow(capsule)
    client.run_error = error
    report = compare_run(capsule, RUN, client=client, tracking_uri=URI)
    assert report.mlflow_run == run
    assert {(i.state, i.sides, i.mlflow) for i in report.items} == {(state, ("mlflow",), None)}
    assert SECRET not in report.model_dump_json() + caplog.text


def test_another_run_in_the_answer_is_not_compared(capsule: Path) -> None:
    client = Mlflow(capsule)
    client.run_id = "b" * 32
    report = compare_run(capsule, RUN, client=client)
    assert report.mlflow_run == "identity_mismatch"
    assert {i.state for i in report.items} == {"not_readable"}


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"unloadable": {"t2"}}, "trace_spans_unavailable"),
        ({"traces": [_trace("t1", _span("1", "TOOL"), recorded=2)]}, "trace_spans_unavailable"),
        ({"traces": [_trace("t1", _span("1", "TOOL"), state="IN_PROGRESS")]}, "trace_in_progress"),
        ({"trace_error": TimeoutError(URI)}, "timeout"),
        ({"trace_error": NotThere("no")}, "not_found"),
        ({"endless": True}, "too_many_traces"),
        ({"elsewhere": [_uncounted({})]}, "trace_span_count_unknown"),
        ({"elsewhere": [_uncounted({"mlflow.trace.sizeStats": "{}"})]},
         "trace_span_count_unknown"),
        ({"elsewhere": [_uncounted({"mlflow.trace.sizeStats": '{"num_spans": "2"}'})]},
         "trace_span_count_unknown"),
    ],
)
def test_traces_read_in_part_give_no_count(
    capsule: Path, change: dict[str, Any], reason: str
) -> None:
    client = Mlflow(capsule)
    client.experiments = ["7", "8"]
    vars(client).update(change)
    report = compare_run(capsule, RUN, client=client)
    for name in ("model_calls", "tool_calls"):
        item = _items(report)[name]
        assert (item.state, item.sides, item.reason) == ("not_readable", ("mlflow",), reason)
        assert item.mlflow is None
    assert report.mlflow_traces is None
    assert _items(report)["outcome"].state == "same"


def test_records_the_capsule_lost_are_not_a_difference(capsule: Path) -> None:
    _write(capsule, tool_call_count=3)
    items = _items(compare_run(capsule, RUN, client=Mlflow(capsule)))
    tools = items["tool_calls"]
    assert (tools.state, tools.sides, tools.reason) == (
        "not_readable", ("capsule",), "records_lost",
    )
    assert items["model_calls"].state == "same"

    (capsule / "tool-calls.jsonl").unlink()
    (capsule / "tool-calls.jsonl").symlink_to(capsule / "model-calls.jsonl")
    with pytest.raises(MlflowLinkError):
        compare_run(capsule, RUN, client=Mlflow(capsule))


def _health(capsule: Path, **blocks: dict[str, int]) -> None:
    (capsule / "capture-health.json").write_text(json.dumps(blocks), encoding="utf-8")


def _verdicts(report: RunComparison) -> dict[str, tuple[str, str | None]]:
    items = _items(report)
    return {name: (items[name].state, items[name].reason) for name in ("model_calls", "tool_calls")}


@pytest.mark.parametrize(
    ("wire_capture", "reason"),
    [
        ("unavailable", "no_capture_hook"),
        ("not-reported", "no_capture_hook"),
        ("none-active", "no_capture_hook"),
        ("skipped-concurrent", "no_capture_hook"),
        ("unknown", "no_capture_hook"),
        ("scoped-truncated", "capture_truncated"),
    ],
)
@pytest.mark.parametrize("mlflow_has_more", [False, True])
def test_calls_that_may_not_have_been_seen_give_no_verdict(
    capsule: Path, wire_capture: str, reason: str, mlflow_has_more: bool
) -> None:
    _write(capsule, metadata={"wire_capture": wire_capture})
    client = Mlflow(capsule)
    if mlflow_has_more:  # equal counts would read "same", unequal ones "different"
        client.traces.append(_trace("t9", _span("1", "LLM"), _span("2", "TOOL")))
    report = compare_run(capsule, RUN, client=client)
    assert _verdicts(report) == dict.fromkeys(("model_calls", "tool_calls"), ("inconclusive", reason))
    calls = _items(report)["model_calls"]
    # Both counts stay readable: the capsule's is a lower bound.
    assert (calls.sides, calls.capsule, calls.mlflow) == (("capsule",), 2, 2 + mlflow_has_more)
    assert _items(report)["outcome"].state == "same"


@pytest.mark.parametrize("wire_capture", ["installed", "installed-contended", "scoped-concurrent"])
def test_a_hook_that_saw_everything_leaves_the_verdict(capsule: Path, wire_capture: str) -> None:
    _write(capsule, metadata={"wire_capture": wire_capture})
    report = compare_run(capsule, RUN, client=Mlflow(capsule))
    assert {i.state for i in report.items} == {"same"}, report


def test_no_hook_and_no_recorded_call_is_not_a_missing_call(capsule: Path) -> None:
    _write(capsule, metadata={"wire_capture": "none-active"}, tool_call_count=0)
    (capsule / "tool-calls.jsonl").unlink()
    tools = _items(compare_run(capsule, RUN, client=Mlflow(capsule)))["tool_calls"]
    assert (tools.state, tools.reason, tools.capsule, tools.mlflow) == (
        "inconclusive", "no_capture_hook", None, 1,
    )


def test_a_drop_that_may_not_be_a_loss_gives_no_verdict_for_its_stream(capsule: Path) -> None:
    drops = {"tool-calls.jsonl": 1}
    _health(capsule, dropped_events=drops, uncertain_events=drops)
    report = compare_run(capsule, RUN, client=Mlflow(capsule))
    assert _verdicts(report) == {
        "model_calls": ("same", None),
        "tool_calls": ("inconclusive", "drops_uncertain"),
    }


@pytest.mark.parametrize(
    ("skipped", "expected"),
    [("2", ("inconclusive", "import_spans_skipped")), ("0", ("same", None))],
)
def test_an_import_that_skipped_spans_gives_no_verdict(
    capsule: Path, skipped: str, expected: tuple[str, str | None]
) -> None:
    _write(capsule, capture_mode="otel-import", metadata={"otlp.spans_skipped": skipped})
    report = compare_run(capsule, RUN, client=Mlflow(capsule))
    assert _verdicts(report) == dict.fromkeys(("model_calls", "tool_calls"), expected)


def test_every_reason_is_named_and_a_side_not_read_comes_first(capsule: Path) -> None:
    _write(
        capsule,
        capture_mode="otel-import",
        metadata={"otlp.spans_skipped": "1", "wire_capture": "not-reported"},
    )
    client = Mlflow(capsule)
    assert _items(compare_run(capsule, RUN, client=client))["model_calls"].reason == (
        "no_capture_hook, import_spans_skipped"
    )
    client.trace_error = TimeoutError(URI)
    assert _verdicts(compare_run(capsule, RUN, client=client)) == dict.fromkeys(
        ("model_calls", "tool_calls"), ("not_readable", "timeout")
    )


def test_a_new_field_is_a_new_schema_version_and_old_reports_still_load(capsule: Path) -> None:
    report = compare_run(capsule, RUN, client=Mlflow(capsule))
    assert report.schema_version == "0.3.0"
    old = report.model_dump(mode="json") | {"schema_version": "0.1.0"}
    del old["sources"], old["independent_outcome"]
    for item in old["items"]:
        del item["lower_bound"]
    assert RunComparison.model_validate(old).schema_version == "0.1.0"


@pytest.mark.parametrize(
    ("ours", "theirs", "state"),
    [
        ("success", "FINISHED", "same"), ("success", "FAILED", "different"),
        ("failure", "FAILED", "same"), ("aborted", "FAILED", "same"),
        ("failure", "FINISHED", "different"), ("partial", "FINISHED", "not_comparable"),
        ("success", "RUNNING", "not_comparable"), (None, "FINISHED", "missing"),
    ],
)
def test_outcomes(capsule: Path, ours: str | None, theirs: str, state: str) -> None:
    _write(capsule, status=ours)
    client = Mlflow(capsule)
    client.status = theirs
    assert _items(compare_run(capsule, RUN, client=client))["outcome"].state == state


def test_a_published_record_says_nothing_about_the_outcome(capsule: Path) -> None:
    _write(capsule, status="failure")
    client = Mlflow(capsule)
    client.tags["novafabric.sync.record_id"] = CAPSULE_RUN_ID
    assert _items(compare_run(capsule, RUN, client=client))["outcome"].state == "not_comparable"


def test_a_secret_in_a_tag_is_not_repeated(capsule: Path) -> None:
    client = Mlflow(capsule)
    token = "ghp_" + "a1B2" * 9
    client.tags["mlflow.source.git.commit"] = token
    report = compare_run(capsule, RUN, client=client)
    assert _items(report)["git_commit"].state == "different"
    assert token not in report.model_dump_json()


@pytest.mark.parametrize("run_id", ["", "../x", "a b"])
def test_bad_arguments(capsule: Path, run_id: str) -> None:
    with pytest.raises(MlflowLinkError):
        compare_run(capsule, run_id, client=Mlflow(capsule))
    with pytest.raises(MlflowLinkError, match="tracking_uri"):
        compare_run(capsule, RUN)


def test_cli_adds_the_comparison_only_when_asked(
    capsule: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    made: list[str] = []

    def client(tracking_uri: str) -> Mlflow:
        made.append(tracking_uri)
        return Mlflow(capsule)

    monkeypatch.setitem(sys.modules, "mlflow", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "mlflow.tracking", SimpleNamespace(MlflowClient=client))
    _dialled(monkeypatch, None)
    command = ["completeness", str(capsule), "--coverage"]
    plain = CliRunner().invoke(evidence_app, command)
    assert plain.exit_code == 0 and "mlflow" not in json.loads(plain.output)
    assert made == []

    asked = CliRunner().invoke(evidence_app, [*command, "--mlflow-run", RUN, "--mlflow-uri", URI])
    assert asked.exit_code == 0, asked.output
    document = json.loads(asked.output)
    compared = document.pop("mlflow")
    assert document == json.loads(plain.output)
    assert made == [URI] and SECRET not in asked.output
    assert {i["state"] for i in compared["items"]} == {"same"}


@pytest.mark.parametrize(
    "options",
    [
        ["--coverage", "--mlflow-run", RUN], ["--coverage", "--mlflow-uri", URI],
        ["--mlflow-run", RUN, "--mlflow-uri", URI],
        ["--coverage", "--mlflow-run", "a b", "--mlflow-uri", URI],
    ],
)
def test_cli_refuses_half_a_request(capsule: Path, options: list[str]) -> None:
    result = CliRunner().invoke(evidence_app, ["completeness", str(capsule), *options])
    assert result.exit_code == 2
    assert SECRET not in result.output


def test_traces_of_the_run_in_another_experiment_are_counted(capsule: Path) -> None:
    client = Mlflow(capsule)
    client.experiments = ["7", "8"]
    client.elsewhere = [_trace("t8", _span("1", "LLM"))]
    report = compare_run(capsule, RUN, client=client)
    calls = _items(report)["model_calls"]
    assert (calls.state, calls.capsule, calls.mlflow) == ("different", 2, 3)
    assert report.mlflow_traces == 3


def test_a_trace_that_comes_twice_counts_once(capsule: Path) -> None:
    client = Mlflow(capsule)
    client.traces.append(client.traces[0])
    assert _items(compare_run(capsule, RUN, client=client))["model_calls"].state == "same"


def test_the_client_must_read_the_address_that_is_named(capsule: Path) -> None:
    with pytest.raises(MlflowLinkError, match="does not say"):
        compare_run(capsule, RUN, tracking_uri="https://other.example", client=Mlflow(capsule))


def test_a_mistyped_sqlite_address_is_refused_and_not_made(capsule: Path, tmp_path: Path) -> None:
    options = ["--coverage", "--mlflow-run", RUN, "--mlflow-uri", f"sqlite:///{tmp_path}/typo.db"]
    result = CliRunner().invoke(evidence_app, ["completeness", str(capsule), *options])
    assert result.exit_code == 2 and "does not exist" in result.output
    assert not (tmp_path / "typo.db").exists()


# MLflow retries a connection it cannot make 7 times, up to 120 seconds each, with waits of
# about 4 minutes between them. The command used to sit through all of that.


def _dialled(monkeypatch: pytest.MonkeyPatch, answer: Any) -> list[tuple[Any, float]]:
    """Replace the network: *answer* is raised, or a socket is returned. Returns the calls."""
    calls: list[tuple[Any, float]] = []

    def connect(address: Any, timeout: float) -> Any:
        calls.append((address, timeout))
        if answer is not None:
            raise answer
        return contextlib.nullcontext()

    monkeypatch.setattr(socket, "create_connection", connect)
    for name in ("http_proxy", "https_proxy", "all_proxy", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.upper(), raising=False)
    monkeypatch.delenv("MLFLOW_HTTP_REQUEST_TIMEOUT", raising=False)
    return calls


def _installed(monkeypatch: pytest.MonkeyPatch, capsule: Path) -> list[str]:
    """A stand-in ``mlflow`` package. Returns the run ids its client is asked for."""
    asked: list[str] = []

    class Client(Mlflow):
        def get_run(self, run_id: str) -> Any:
            asked.append(run_id)
            return super().get_run(run_id)

    tracking = SimpleNamespace(MlflowClient=lambda tracking_uri: Client(capsule))
    monkeypatch.setitem(sys.modules, "mlflow", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "mlflow.tracking", tracking)
    return asked


@pytest.mark.parametrize(
    ("answer", "state"),
    [(socket.gaierror(-2, "Name or service not known"), "unreachable"),
     (ConnectionRefusedError(111, "refused"), "unreachable"),
     (TimeoutError("timed out"), "timeout"), (UnicodeError("label too long"), "unavailable")],
)
def test_a_server_that_cannot_be_reached_is_not_left_to_mlflows_retries(
    capsule: Path, monkeypatch: pytest.MonkeyPatch, answer: Exception, state: str
) -> None:
    calls = _dialled(monkeypatch, answer)
    asked = _installed(monkeypatch, capsule)
    options = ["--coverage", "--mlflow-run", RUN, "--mlflow-uri", f"http://u:{SECRET}@h.invalid"]
    result = CliRunner().invoke(evidence_app, ["completeness", str(capsule), *options])
    assert result.exit_code == 0 and SECRET not in result.output
    assert json.loads(result.stdout)["mlflow"]["mlflow_run"] == state
    assert calls == [(("h.invalid", 80), 10.0)]
    assert asked == []


@pytest.mark.parametrize("uri", ["http://h:notaport", "http://[::1", "http://h:99999", "http://"])
def test_a_malformed_server_url_is_unavailable(
    capsule: Path, monkeypatch: pytest.MonkeyPatch, uri: str
) -> None:
    calls = _dialled(monkeypatch, None)
    asked = _installed(monkeypatch, capsule)
    assert compare_run(capsule, RUN, tracking_uri=uri).mlflow_run == "unavailable"
    assert (calls, asked) == ([], [])


def test_a_server_that_answers_is_read_with_mlflows_own_settings(
    capsule: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _dialled(monkeypatch, None)
    asked = _installed(monkeypatch, capsule)
    before = {k: v for k, v in os.environ.items() if k.startswith("MLFLOW_")}
    assert compare_run(capsule, RUN, tracking_uri="https://h.example").mlflow_run == "found"
    assert calls == [(("h.example", 443), 10.0)] and asked == [RUN]
    assert before == {k: v for k, v in os.environ.items() if k.startswith("MLFLOW_")}


def test_a_timeout_the_operator_set_is_used(capsule: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _dialled(monkeypatch, None)
    _installed(monkeypatch, capsule)
    monkeypatch.setenv("MLFLOW_HTTP_REQUEST_TIMEOUT", "45")
    compare_run(capsule, RUN, tracking_uri="http://h.example:5000")
    assert calls == [(("h.example", 5000), 45.0)]


@pytest.mark.parametrize(
    ("uri", "env", "direct"),
    [
        ("http://h.example", {"http_proxy": "http://proxy:3128"}, 0),
        ("https://h.example", {"all_proxy": "http://proxy:3128"}, 0),
        ("http://h.example", {"http_proxy": "http://proxy:3128", "no_proxy": "h.example"}, 1),
        ("file:./mlruns", {}, 0),
    ],
)
def test_only_a_server_this_process_would_dial_itself_is_dialled(
    capsule: Path, monkeypatch: pytest.MonkeyPatch, uri: str, env: dict[str, str], direct: int
) -> None:
    calls = _dialled(monkeypatch, None)
    asked = _installed(monkeypatch, capsule)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    compare_run(capsule, RUN, tracking_uri=uri)
    assert len(calls) == direct and asked == [RUN]


@pytest.mark.parametrize("sync", ["failed", "damaged"])
def test_a_pod_capsule_that_did_not_come_back_whole_gives_no_verdict(
    capsule: Path, sync: str
) -> None:
    _write(capsule, metadata={"wire_capture": "installed", "in_pod_capsule_sync": sync})
    report = compare_run(capsule, RUN, client=Mlflow(capsule))
    assert _verdicts(report) == dict.fromkeys(
        ("model_calls", "tool_calls"), ("inconclusive", "pod_sync_incomplete")
    )
