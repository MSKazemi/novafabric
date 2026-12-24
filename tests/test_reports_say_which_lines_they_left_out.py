"""A report that skips a line of a capsule file says how many it left out, on stderr."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()

RUN_ID = "01SKIPPEDLINES0000000001"
# Not JSON, not an object, and nested deeper than the decoder follows.
BAD = "{torn\n[1]\n" + "[" * 100_000 + "\n"
CALLS, TOOLS, TRACE = "model-calls.jsonl", "tool-calls.jsonl", "trace.jsonl"
LINEAGE, SAMPLES = "lineage.jsonl", "energy-samples.jsonl"

CASES = {
    "cost-table": (["cost", "estimate"], [CALLS], "the estimate"),
    "cost-json": (["cost", "estimate", "--format", "json"], [CALLS], "the estimate"),
    "graph": (["graph", "agent"], [CALLS, TOOLS, TRACE], "the graph"),
    "graph-digest": (["graph", "agent", "--digest"], [CALLS, TOOLS, TRACE], "the graph"),
    "prov-json": (["lineage", "export-prov", "-o", "{out}"], [LINEAGE], "the PROV document"),
    "prov-n": (
        ["lineage", "export-prov", "--format", "prov-n", "-o", "{out}"],
        [LINEAGE],
        "the PROV document",
    ),
    "inspect": (["eval", "export-inspect", "-o", "{out}"], [CALLS], "the Inspect log"),
    "export-aibom": (["export-aibom", "-o", "{out}"], [CALLS, TOOLS], "the AI-SBOM"),
    "aibom-generate": (["aibom", "generate", "--force"], [CALLS, TOOLS], "the AI-SBOM"),
    "media": (["media", "list"], [CALLS], "the media list"),
    "media-json": (["media", "list", "--json"], [CALLS], "the media list"),
    "energy": (
        ["energy", "attest", "-o", "{out}"],
        [CALLS, TOOLS, SAMPLES],
        "the energy receipts",
    ),
}


def _capsule(parent: Path) -> Path:
    capsule = parent / RUN_ID
    capsule.mkdir(parents=True)
    manifest = {
        "schema_version": "0.1.0",
        "run_id": RUN_ID,
        "created_at": "2026-05-17T10:00:00+00:00",
        "finished_at": "2026-05-17T10:00:01+00:00",
        "duration_ms": 1000,
        "command": ["python", "agent.py"],
        "exit_code": 0,
        "status": "success",
    }
    (capsule / "capsule.yaml").write_text(yaml.safe_dump(manifest))
    call = {
        "model_call_id": "c1",
        "span_id": "s1",
        "gen_ai.request.model": "m-1",
        "duration_ms": 5,
    }
    edge = {
        "edge_type": "consumed",
        "source": {"kind": "run", "run_id": RUN_ID},
        "target": {"kind": "asset", "asset_ref": "docs@1.0.0"},
    }
    good = {
        CALLS: call,
        TOOLS: {"tool_call_id": "t1", "span_id": "s2", "tool_name": "search", "duration_ms": 5},
        TRACE: {"span_id": "s0", "name": "run", "kind": "internal"},
        LINEAGE: edge,
    }
    for name, record in good.items():
        (capsule / name).write_text(json.dumps(record) + "\n")
    (capsule / SAMPLES).write_text("")
    return capsule


def _warnings(stderr: str) -> list[str]:
    return [line for line in stderr.splitlines() if "could not be read" in line]


@pytest.mark.parametrize("case", sorted(CASES))
def test_a_report_warns_about_the_lines_it_left_out(tmp_path: Path, case: str) -> None:
    args, names, missing_from = CASES[case]
    capsule = _capsule(tmp_path)
    argv = [*(a.format(out=tmp_path / "out.json") for a in args), str(capsule)]

    whole = runner.invoke(app, argv)
    assert whole.exit_code == 0, whole.output
    assert _warnings(whole.stderr) == []

    for name in names:
        with (capsule / name).open("a") as fh:
            fh.write(BAD)
    partial = runner.invoke(app, argv)

    assert partial.exit_code == 0, partial.output
    assert partial.stdout == whole.stdout
    assert _warnings(partial.stderr) == [
        f"warning: {capsule}: 3 lines of {name} could not be read and are not in {missing_from}"
        for name in names
    ]


def test_one_line_is_named_in_the_singular(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path)
    with (capsule / CALLS).open("a") as fh:
        fh.write("null\n")
    result = runner.invoke(app, ["cost", "estimate", str(capsule)])
    assert _warnings(result.stderr) == [
        f"warning: {capsule}: 1 line of {CALLS} could not be read and is not in the estimate"
    ]


def test_a_line_the_reader_keeps_is_not_counted(tmp_path: Path) -> None:
    """A byte that is not UTF-8 inside a string is replaced: the call is in the estimate."""
    capsule = _capsule(tmp_path)
    (capsule / CALLS).write_bytes(b'{"gen_ai.request.model": "m-\xff"}\n\n')
    result = runner.invoke(app, ["cost", "estimate", "--format", "json", str(capsule)])
    assert json.loads(result.stdout)["calls"] == 1
    assert _warnings(result.stderr) == []


def test_an_imported_inspect_log_does_not_speak_of_model_calls(tmp_path: Path) -> None:
    """Its export holds the imported samples, not the run, so no call is missing from it."""
    from novafabric.eval.inspect_interop import IMPORT_RECORD_PATH

    capsule = _capsule(tmp_path)
    (capsule / CALLS).write_text(BAD)
    record = capsule / IMPORT_RECORD_PATH
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text("{}")
    result = runner.invoke(app, ["eval", "export-inspect", str(capsule)])
    assert result.exit_code == 0, result.output
    assert _warnings(result.stderr) == []


@pytest.mark.parametrize(
    ("path", "body", "names"),
    [
        ("/api/lineage/export-prov", {"run_id": RUN_ID}, [LINEAGE]),
        ("/api/compliance/export/aibom", {"run_id": RUN_ID}, [CALLS, TOOLS]),
        ("/api/aibom/generate", {"run_id": RUN_ID, "force": True}, [CALLS, TOOLS]),
        ("/api/aibom/generate", {"all": True, "force": True}, [CALLS, TOOLS]),
    ],
)
def test_the_api_answers_how_many_lines_were_left_out(
    tmp_path: Path, path: str, body: dict[str, object], names: list[str]
) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from novafabric.serve.app import create_app

    capsule = _capsule(tmp_path / "runs")
    token = "test-" + "skipped-lines"
    client = TestClient(
        create_app(capsule_dir=capsule.parent, db_path=tmp_path / "r.db", token=token)
    )
    headers = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {token}"}

    assert client.post(path, json=body, headers=headers).json()["skipped_lines"] == 0
    for name in names:
        with (capsule / name).open("a") as fh:
            fh.write("{torn\n[1]\n")  # the server refuses a run nested as deep as BAD
    answer = client.post(path, json=body, headers=headers).json()
    assert answer["ok"] is True
    assert answer["skipped_lines"] == 2 * len(names)
