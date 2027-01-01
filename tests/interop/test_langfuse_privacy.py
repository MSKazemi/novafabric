"""What the Langfuse export and imports must never pass on, and never mix.

A key and a line of prose are planted in every field that is read. The receiver is a
local stub; the same claims against a real server are in ``integrations/langfuse/live``.
"""

from __future__ import annotations

import ast
import copy
import json
import logging
import socket
import threading
import time
import traceback
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.eval.annotation_store import annotation_subject_digest
from novafabric.eval.scores import ScoreSource, read_scores
from novafabric.interop.langfuse_scores import (
    EvaluatorBinding,
    LangfuseScoreImportError,
    LangfuseScoreResult,
    import_langfuse_scores,
    map_langfuse_scores,
)
from novafabric.interop.otlp_delivery import deliver_capsule
from novafabric.interop.otlp_export import OtlpExportError, build_trace_request, export_capsule
from novafabric.otel.genai_ingest import (
    _protobuf_to_payload,
    ingest_otlp_json,
    write_ingest_capsule,
)

from .test_otlp_delivery import Stub, stub, waits  # noqa: F401 -- fixtures

FIXTURES = Path(__file__).parents[1] / "fixtures"
SCORES = FIXTURES / "langfuse-scores" / "langfuse-4.104.0-api-v3.json"
SDK_RUN = FIXTURES / "otlp" / "langfuse-sdk-5.3.0" / "run.pb"
#: A Langfuse secret key as the server makes them, in two pieces for the scanners.
KEY = "sk-" + "lf-" + "a1b2c3d4-e5f6-4a7b-8c9d-0e1f2a3b4c5d"
PROSE = "CANARY customer"
RUN_ID = "01HZY0000000000000000000AA"


@pytest.fixture(autouse=True)
def _home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("NOVA_CAPTURE_LEVEL", raising=False)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))


def _strings(value: Any, path: tuple[Any, ...] = ()) -> Iterator[tuple[Any, ...]]:
    """The path of every string in a JSON value."""
    if isinstance(value, dict):
        for key, item in value.items():
            yield from _strings(item, (*path, key))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _strings(item, (*path, index))
    elif isinstance(value, str):
        yield path


def _with(value: Any, path: tuple[Any, ...], new: Any) -> Any:
    changed = copy.deepcopy(value)
    at = changed
    for step in path[:-1]:
        at = at[step]
    at[path[-1]] = new
    return changed


def _text_of(directory: Path) -> str:
    """Every file name and content below *directory*."""
    return "\n".join(
        f"{path}\n{path.read_bytes().decode('utf-8', 'replace') if path.is_file() else ''}"
        for path in directory.rglob("*")
    )


# -- export: no field of a capsule carries a key or content out ---------------

MANIFEST = {
    "run_id": RUN_ID, "status": "failure", "provider": "openai", "agent_name": "planner",
    "model": "m", "created_at": "2026-07-04T00:00:00Z", "finished_at": "2026-07-04T00:00:02Z",
    "command": ["python", "agent.py"], "environment": {"API_KEY": "x"}, "error": "e",
}
MODEL_CALL = {
    "gen_ai.system": "openai", "gen_ai.operation.name": "chat", "gen_ai.request.model": "m",
    "gen_ai.response.model": "m-1", "gen_ai.response.finish_reasons": ["stop"],
    "gen_ai.usage.input_tokens": 11, "gen_ai.usage.output_tokens": 7, "log_level": "info",
    "gen_ai.request.messages": [{"role": "user", "content": "q"}],
    "gen_ai.response.choices": [{"message": {"content": "a"}}],
    "started_at": "2026-07-04T00:00:00Z", "finished_at": "2026-07-04T00:00:01Z",
    "parent_span_id": "s-1", "status": "error", "error": "e",
}
TOOL_CALL = {
    "tool_name": "search", "arguments": {"q": "x"}, "result": "r", "status": "error",
    "error": "e", "parent_span_id": "s-1", "log_level": "warn",
}
STEP = {
    "span_id": "s-1", "parent_span_id": "s-0", "name": "step", "status": "error",
    "started_at": "2026-07-04T00:00:00Z", "attributes": {"k": "v"},
}
#: Names are sent, redacted; everything else that is text is not sent at all.
NAMES = {
    ("capsule.yaml", "run_id"), ("capsule.yaml", "provider"), ("capsule.yaml", "agent_name"),
    ("model-calls.jsonl", "gen_ai.system"), ("model-calls.jsonl", "gen_ai.operation.name"),
    ("model-calls.jsonl", "gen_ai.request.model"), ("model-calls.jsonl", "gen_ai.response.model"),
    ("model-calls.jsonl", "gen_ai.response.finish_reasons"), ("tool-calls.jsonl", "tool_name"),
}


def _capsule(directory: Path, records: dict[str, dict[str, Any]]) -> Path:
    directory.mkdir(parents=True)
    for name, record in records.items():
        text = yaml.safe_dump(record) if name == "capsule.yaml" else json.dumps(record) + "\n"
        (directory / name).write_text(text, encoding="utf-8")
    return directory


def test_no_field_of_a_capsule_carries_a_key_or_content_out(
    tmp_path: Path, stub: Stub, caplog: pytest.LogCaptureFixture  # noqa: F811
) -> None:
    caplog.set_level(logging.DEBUG)
    records: dict[str, dict[str, Any]] = {
        "capsule.yaml": MANIFEST, "model-calls.jsonl": MODEL_CALL,
        "tool-calls.jsonl": TOOL_CALL, "trace.jsonl": STEP,
    }
    sent_names = set()
    for number, (file, field) in enumerate((f, k) for f, r in records.items() for k in r):
        # As its text, in place of another type, inside a list or map, and as a field name.
        for shape, planted in enumerate(
            (f"{PROSE} {KEY}", [f"{PROSE} {KEY}"], {KEY: f"{PROSE} {KEY}"})
        ):
            changed = {**records, file: {**records[file], field: planted, KEY: PROSE}}
            capsule = _capsule(tmp_path / f"{number}-{shape}", changed)
            try:
                result = deliver_capsule(
                    capsule, stub.url, allowed_hosts=["127.0.0.1"], receipt_dir=tmp_path / "r")
            except OtlpExportError as exc:
                assert KEY not in "".join(traceback.format_exception(exc))
                continue
            assert result.status == "accepted"
            body = stub.bodies[-1].decode()
            assert KEY not in body + repr(result), (file, field, shape)
            if "CANARY" in body:
                sent_names.add((file, field))
    assert sent_names == NAMES, sent_names ^ NAMES
    assert KEY not in _text_of(tmp_path / "r")
    assert caplog.records
    assert KEY not in caplog.text


@pytest.mark.parametrize(
    "manifest",
    [
        f"run_id: r\nx: *{KEY}\n",
        f"run_id: !{KEY} r\n",
        f"run_id: r\n  note: {PROSE}\n",
        f"run_id: r\n{PROSE}\n",
        f'run_id: "{PROSE}\n',
    ],
)
def test_the_error_for_an_unreadable_capsule_does_not_quote_it(
    tmp_path: Path, manifest: str
) -> None:
    (tmp_path / "capsule.yaml").write_text(manifest, encoding="utf-8")

    with pytest.raises(OtlpExportError, match=r"capsule\.yaml not read") as caught:
        build_trace_request(tmp_path)

    shown = "".join(traceback.format_exception(caught.value))
    # YAML cuts what it quotes, so look for the start of each.
    assert KEY[:12] not in shown
    assert "CANARY" not in shown


# -- score import ---------------------------------------------------------------


def _records() -> list[dict[str, Any]]:
    records = json.loads(SCORES.read_text(encoding="utf-8"))["data"]
    return [r for r in records if r["subject"]["kind"] == "trace" and r["dataType"] == "NUMERIC"]


def _score_capsule(directory: Path) -> Path:
    return _capsule(directory, {"capsule.yaml": {"run_id": RUN_ID, "status": "success"}})


def _map(capsule: Path, records: list[dict[str, Any]], **kwargs: Any) -> LangfuseScoreResult:
    binding = EvaluatorBinding("made-up-check", "sha256:" + "c" * 64, source=ScoreSource.CODE)
    trace = _records()[0]["subject"]["id"]
    return map_langfuse_scores(
        json.dumps(records).encode(),
        subjects={("trace", trace): annotation_subject_digest(capsule)},
        evaluators={(name, "API"): binding for name in ("numeric", "changed")},
        **kwargs,
    )


def test_no_field_of_a_score_carries_a_key_or_content_in(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    record = _records()[0]
    fields = [(key,) for key in record] + [("subject", key) for key in record["subject"]]
    taken = set()
    for number, (path, planted) in enumerate((p, v) for p in fields for v in (KEY, PROSE)):
        capsule = _score_capsule(tmp_path / str(number))
        # The field holds it, and another field is named like it.
        changed = {**_with(record, path, planted), planted: "x"}
        result = _map(capsule, [changed])
        items = import_langfuse_scores(capsule, result)
        if [item.status for item in items] == ["imported"]:
            taken.add(path)
        for text in (_text_of(capsule), repr(result), repr(items), caplog.text):
            assert planted not in text, path
    # Not vacuous: a field that is not read does not keep the score out.
    assert taken == {
        (key,) for key in ("projectId", "environment", "createdAt", "updatedAt", "comment",
                           "configId", "metadata")}


def test_a_score_whose_id_is_a_key_is_named_by_its_position_only(tmp_path: Path) -> None:
    good = _records()[0]
    result = _map(_score_capsule(tmp_path / "c"), [good, {**good, "id": KEY}])

    assert [m.langfuse_id for m in result.mapped] == [good["id"]]
    ((index, langfuse_id, reason),) = [
        (u.index, u.langfuse_id, u.reason) for u in result.unmapped
    ]
    assert (index, langfuse_id, reason) == (1, None, "id_looks_like_a_secret")


@pytest.mark.parametrize(
    "score_id",
    [str(uuid.UUID(int=7 << 60)), "cm4x8k2p90001qw12er34ty56", "0af7651916cd43dd8448eb211c80319c",
     "0af7651916cd43dd8448eb211c80319c-helpful", "score-numeric"],
)
def test_the_ids_langfuse_and_its_users_make_are_not_taken_for_keys(
    tmp_path: Path, score_id: str
) -> None:
    result = _map(_score_capsule(tmp_path / "c"), [{**_records()[0], "id": score_id}])
    assert [m.langfuse_id for m in result.mapped] == [score_id]


# -- two projects -----------------------------------------------------------------


def _of_two_projects() -> list[dict[str, Any]]:
    """The same run and the same score id in both, as after an export to each."""
    ours = _records()[0]
    return [{**ours, "projectId": "their-project", "value": 0.99}, ours]


def test_a_file_of_two_projects_is_refused_until_one_is_named(tmp_path: Path) -> None:
    capsule = _score_capsule(tmp_path / "c")
    with pytest.raises(LangfuseScoreImportError, match="more than one Langfuse project"):
        _map(capsule, _of_two_projects())

    result = _map(capsule, _of_two_projects(), project_id="nova-live-project")

    assert [(u.index, u.reason) for u in result.unmapped] == [(0, "other_project")]
    assert [i.status for i in import_langfuse_scores(capsule, result)] == ["imported"]
    assert [s.value for s in read_scores(capsule / "scores.jsonl")] == [0.25]


def test_a_file_of_another_project_gives_nothing_and_says_why(tmp_path: Path) -> None:
    capsule = _score_capsule(tmp_path / "c")
    unnamed = {k: v for k, v in _records()[1].items() if k != "projectId"}

    result = _map(capsule, [_records()[0], unnamed], project_id="their-project")

    assert result.mapped == ()
    assert [u.reason for u in result.unmapped] == ["other_project", "project_not_stated"]


def test_the_project_the_file_names_is_reported(tmp_path: Path) -> None:
    capsule = _score_capsule(tmp_path / "c")
    record = _records()[0]
    assert _map(capsule, [record]).project_id == "nova-live-project"
    assert _map(capsule, [{**record, "projectId": KEY}]).project_id is None
    assert _map(capsule, [{**record, "projectId": {"a": PROSE}}]).project_id is None


# -- import of what Langfuse's own SDK sends -----------------------------------------


@pytest.mark.parametrize("content", ["digest", "full"])
def test_no_field_of_an_sdk_export_carries_a_key_in(
    tmp_path: Path, content: str, caplog: pytest.LogCaptureFixture
) -> None:
    """At the default and with content kept on purpose: a key is masked in both."""
    caplog.set_level(logging.DEBUG)
    payload = _protobuf_to_payload(SDK_RUN.read_bytes())
    block = payload["resourceSpans"][0]
    block["scopeSpans"] = block["scopeSpans"][:1]
    block["scopeSpans"][0]["spans"] = block["scopeSpans"][0]["spans"][:1]  # a generation
    calls = 0
    for number, path in enumerate(_strings(payload)):
        result = ingest_otlp_json(_with(payload, path, KEY), content=content)
        calls += len(result.model_calls)
        write_ingest_capsule(result, tmp_path / str(number))
        assert KEY not in _text_of(tmp_path / str(number)), path
    assert calls > number / 2  # else nothing was read, and the lines above prove nothing
    assert KEY not in caplog.text


@pytest.mark.parametrize("planted", [PROSE, [PROSE], {"text": PROSE}])
def test_prose_in_the_place_of_a_token_count_is_not_kept(tmp_path: Path, planted: Any) -> None:
    payload = _protobuf_to_payload(SDK_RUN.read_bytes())
    planted_in = 0
    for scope in payload["resourceSpans"][0]["scopeSpans"]:
        for span in scope["spans"]:
            for attribute in span["attributes"]:
                if attribute["key"] == "langfuse.observation.usage_details":
                    usage = json.dumps({"input": planted, "output": 7})
                    attribute["value"] = {"stringValue": usage}
                    planted_in += 1

    result = ingest_otlp_json(payload)

    assert planted_in > 0
    assert "CANARY" not in _text_of(write_ingest_capsule(result, tmp_path / "out"))
    # The count beside it is still read, for each call.
    assert {call.get("gen_ai.usage.output_tokens") for call in result.model_calls} == {7}


# -- bounded in time -------------------------------------------------------------------


def test_a_receiver_that_answers_a_byte_at_a_time_does_not_hold_the_export(
    tmp_path: Path,
) -> None:
    capsule = _score_capsule(tmp_path / "c")
    done = threading.Event()
    with socket.create_server(("127.0.0.1", 0)) as server:

        def drip() -> None:
            connection, _ = server.accept()
            with connection:
                try:
                    connection.sendall(b"HTTP/1.1 200 OK\r\nx-slow: ")
                    while not done.wait(0.05):  # well inside the timeout, each time
                        connection.sendall(b"a")
                except OSError:
                    pass  # cut by the sender, which is what is tested

        thread = threading.Thread(target=drip, daemon=True)
        thread.start()
        began = time.monotonic()
        # The limit is four times the timeout; 20 s is only for a busy machine.
        guard = threading.Timer(20, done.set)
        guard.start()
        try:
            result = export_capsule(
                capsule, f"http://127.0.0.1:{server.getsockname()[1]}/v1", timeout_s=0.5)
        finally:
            guard.cancel()
            cut_by_us = not done.is_set()
            done.set()
        thread.join(5)

    assert cut_by_us, f"still waiting after {time.monotonic() - began:.0f} s"
    assert (result.status, result.http_status) == ("unconfirmed", None)


# -- nothing sends by itself ---------------------------------------------------------

PACKAGE = Path(__file__).parents[2] / "src" / "novafabric"
EXPORTERS = ("otlp_export", "otlp_delivery", "mlflow_otlp", "grc_probo")


def test_no_other_part_of_novafabric_calls_the_exporter() -> None:
    """So capture never waits for Langfuse, and nothing is sent or deleted there by itself."""
    importers = set()
    for path in PACKAGE.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom):
                names = [node.module or "", *(alias.name for alias in node.names)]
            elif isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            else:
                continue
            if any(name.split(".")[-1] in EXPORTERS for name in names):
                importers.add(path.relative_to(PACKAGE).as_posix())
    # grc_probo sends nothing to Langfuse: it reuses the endpoint and time-limit
    # checks, and, being listed above, is itself imported by nothing.
    assert importers == {
        "interop/grc_probo.py",
        "interop/otlp_delivery.py",
        "interop/mlflow_otlp.py",
    }
