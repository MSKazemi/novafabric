"""What survives of a mixed-surface, multi-agent trace (arXiv:2602.10133).

The trace and the ledger in ``fixtures/otlp/mixed-surface`` are written by hand, not
generated from the ingest. Tests named ``test_limit_*`` pin information the capsule loses.
Single-agent field mapping, protobuf parity and malformed shapes are covered elsewhere.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
import yaml

from novafabric.otel.genai_ingest import ingest_otlp_json, write_ingest_capsule

FIXTURE = Path(__file__).parents[1] / "fixtures" / "otlp" / "mixed-surface"
LEDGER = json.loads((FIXTURE / "expected.json").read_text())
HAPPENED, KEPT = LEDGER["happened"], LEDGER["capsule"]


def _payload() -> dict:
    return json.loads((FIXTURE / "trace.json").read_text())


def _spans(payload: dict) -> list[dict]:
    return payload["resourceSpans"][0]["scopeSpans"][0]["spans"]


def _text(capsule: Path) -> str:
    return "".join(
        p.read_text(errors="replace") for p in sorted(capsule.rglob("*")) if p.is_file()
    )


def _lines(capsule: Path, name: str) -> list[dict]:
    return [json.loads(x) for x in (capsule / name).read_text().splitlines()]


def _nova(home: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("NOVAFABRIC_", "NOVA_"))}
    env.update(HOME=str(home), NOVAFABRIC_AUDIT_LOG_PATH=str(home / "audit.log"))
    return subprocess.run(
        [sys.executable, "-c", "from novafabric.cli.main import app; app()", *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=240,
    )


@pytest.fixture(scope="module")
def capsule(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return write_ingest_capsule(
        ingest_otlp_json(_payload()), tmp_path_factory.mktemp("mixed")
    )


def test_the_fixture_is_what_the_ledger_says() -> None:
    spans = _spans(_payload())
    ids = {s["spanId"] for s in spans}
    linked = {s["spanId"]: s["parentSpanId"] for s in spans if "parentSpanId" in s}
    assert len(spans) == KEPT["spans_seen"]
    assert len({s["traceId"] for s in spans}) == HAPPENED["traces"]
    assert len(linked) == HAPPENED["parent_links"]
    assert sum(p not in ids for p in linked.values()) == HAPPENED["dangling_parent_links"]


def test_counts_match_the_ledger(capsule: Path) -> None:
    manifest = yaml.safe_load((capsule / "capsule.yaml").read_text())
    meta = manifest["metadata"]
    assert int(meta["otlp.spans_seen"]) == KEPT["spans_seen"]
    assert int(meta["otlp.spans_ingested"]) == KEPT["spans_ingested"]
    assert int(meta["otlp.spans_skipped"]) == KEPT["spans_skipped"]
    assert int(meta["otlp.spans_repeated"]) == KEPT["spans_repeated"]
    assert int(meta["otlp.trace_count"]) == KEPT["traces"]
    assert manifest["model_call_count"] == KEPT["model_calls"]
    assert manifest["tool_call_count"] == KEPT["tool_calls"]
    assert manifest["status"] == KEPT["run_status"]
    assert manifest["capture_mode"] == "otel-import"
    assert meta["capture_level"] == "ingested-otlp"


def test_a_redelivered_span_is_one_model_call(capsule: Path) -> None:
    models = [m["gen_ai.request.model"] for m in _lines(capsule, "model-calls.jsonl")]
    assert len(models) == len(set(models)) == HAPPENED["model_calls"]


def test_the_calls_of_the_two_traces_are_kept_apart(capsule: Path) -> None:
    root, *traces = _lines(capsule, "trace.jsonl")
    assert len(traces) == KEPT["traces"] == HAPPENED["traces"]
    assert {t["parent_span_id"] for t in traces} == {root["span_id"]}
    calls = _lines(capsule, "model-calls.jsonl") + _lines(capsule, "tool-calls.jsonl")
    assert {c["parent_span_id"] for c in calls} == {t["span_id"] for t in traces}


def test_limit_trace_span_and_parent_identifiers_are_not_kept(capsule: Path) -> None:
    text = _text(capsule)
    for span in _spans(_payload()):
        assert span["traceId"] not in text
        assert span["spanId"] not in text
    assert "ffffffffffffffff" not in text


def test_limit_only_the_first_agent_is_named(capsule: Path) -> None:
    text = _text(capsule)
    assert [a for a in HAPPENED["agents"] if a in text] == KEPT["agent_names"]


def test_limit_contextual_io_is_a_number_and_nothing_else(capsule: Path) -> None:
    text = _text(capsule)
    assert "postgresql" not in text and "POST /items" not in text


def test_a_secret_in_kept_content_is_redacted(tmp_path: Path) -> None:
    secret = "sk-ant-api03-" + "A1b2C3d4" * 12
    payload = _payload()
    chat = _spans(payload)[1]
    chat["attributes"].append(
        {"key": "gen_ai.input.messages", "value": {"stringValue": f"use {secret} now"}}
    )
    # Content storage on: the content is kept, and the secret in it is still masked.
    capsule = write_ingest_capsule(ingest_otlp_json(payload, content="full"), tmp_path)
    assert secret not in _text(capsule)
    assert "use [REDACTED:" in _text(capsule)


def test_concurrent_ingests_do_not_mix(tmp_path: Path) -> None:
    def one(n: int) -> tuple[int, Path]:
        text = (FIXTURE / "trace.json").read_text().replace("model-", f"run{n:02d}-")
        return n, write_ingest_capsule(ingest_otlp_json(json.loads(text)), tmp_path)

    with ThreadPoolExecutor(8) as pool:
        done = list(pool.map(one, range(16)))
    assert len({capsule for _, capsule in done}) == 16
    for n, capsule in done:
        names = {m["gen_ai.request.model"][:5] for m in _lines(capsule, "model-calls.jsonl")}
        assert names == {f"run{n:02d}"}


def test_a_sealed_capsule_verifies_offline_and_is_still_incomplete(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    assert _nova(home, "seal", "init").returncode == 0
    code = (
        "import json,sys;from pathlib import Path;"
        "from novafabric.otel.genai_ingest import ingest_otlp_json,write_ingest_capsule;"
        "print(write_ingest_capsule(ingest_otlp_json(json.loads(Path(sys.argv[1]).read_text())),"
        "Path(sys.argv[2])))"
    )
    env = {"HOME": str(home), "PATH": os.environ["PATH"]}
    made = subprocess.run(
        [sys.executable, "-c", code, str(FIXTURE / "trace.json"), str(tmp_path / "out")],
        env=env, capture_output=True, text=True, timeout=240,
    )  # fmt: skip
    assert made.returncode == 0, made.stderr
    capsule = Path(made.stdout.strip().splitlines()[-1])
    assert _nova(home, "verify", str(capsule)).returncode == 0
    assert not (capsule / "network_events.jsonl").exists()  # the HTTP span is not here

    calls = capsule / "tool-calls.jsonl"
    calls.write_text(calls.read_text().replace("search", "delete"))
    assert _nova(home, "verify", str(capsule)).returncode == 1


def test_an_imported_capsule_has_nothing_a_replay_could_serve(
    capsule: Path, tmp_path: Path
) -> None:
    """No recorded response and no command: the trace describes a run, it cannot re-run it."""
    manifest = yaml.safe_load((capsule / "capsule.yaml").read_text())
    assert manifest["command"] == []
    assert all("response" not in m for m in _lines(capsule, "model-calls.jsonl"))
    done = _nova(tmp_path, "replay", str(capsule), "--mode", "mocked")
    said = " ".join((done.stdout + done.stderr).split())
    assert done.returncode == 1 and "records no command to re-run" in said, said
