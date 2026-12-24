"""No reader prints, exports or serves the raw streams of a capture that was killed.

``nova capture`` and the in-process capsules write ``capsule.yaml`` only after the main secret
scan has redacted the streams. A capsule that holds records but has no manifest was therefore
stopped before that, and its streams are raw. Each reader below is handed such a capsule with a
canary secret in it and must refuse it and print the canary nowhere. After recovery (a
``recovered.json`` beside redacted streams) the capsule is no longer called unredacted.

Which readers refuse, and why: ``nova replay`` and ``nova diff`` resolve a capsule only if it has
``capsule.yaml`` (``cli/_capsule_ref.py``), so they already turn it away; the exports go through
the shared seal guard, which now names the cause; ``nova serve`` finds a run only through its
manifest and answers 404. Not covered here (listed in the change's report): the exports and
readers that open a directory without the shared guard (``nova query``, ``nova search``,
``nova kg``, several ``nova export-*`` commands).
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from novafabric._capsule_incomplete import (
    CAPTURE_INCOMPLETE_KEY,
    CAPTURE_INCOMPLETE_NOTE,
    holds_unredacted_streams,
)
from novafabric.cli.main import app
from novafabric.evidence.signing import generate_keypair
from novafabric.serve.app import create_app

CANARY = ("sk-p" + "roj-Zq7Rt9Lm2Nb4Vc6Xz8Qw1Er3Ty5Ui0OpAs2Df4Gh")
TOKEN = "t" * 40
RUN = "01KUNREDACTED000000000000A"
OTHER = "01KUNREDACTED000000000000B"
COMMAND = "nova doctor --recover"

runner = CliRunner()


def _capsule(store: Path, run_id: str, *, manifest: str | None) -> Path:
    """Streams holding the canary; *manifest* ``None`` is what a killed capture leaves."""
    capsule = store / run_id
    capsule.mkdir(parents=True)
    for stream in ("model-calls.jsonl", "tool-calls.jsonl", "trace.jsonl", "assets.jsonl"):
        (capsule / stream).write_text(json.dumps({"stream": stream, "key": CANARY}) + "\n")
    (capsule / "inputs").mkdir()
    (capsule / "outputs").mkdir()
    (capsule / "outputs" / "stdout.txt").write_text(f"token {CANARY}\n")
    if manifest == "marker":
        (capsule / "capsule.yaml").write_text(yaml.safe_dump({
            "run_id": run_id,
            "capsule_id": run_id,
            "created_at": "2026-12-23T00:00:00Z",
            "command": ["python", "agent.py"],
            "metadata": {CAPTURE_INCOMPLETE_KEY: CAPTURE_INCOMPLETE_NOTE},
        }))
    return capsule


@pytest.fixture
def store(tmp_path: Path) -> Path:
    path = tmp_path / "capsules"
    path.mkdir()
    return path


@pytest.fixture
def killed(store: Path) -> Path:
    return _capsule(store, RUN, manifest=None)


def _assert_refused(result: object, *, names_the_command: bool) -> None:
    text = " ".join((getattr(result, "output", "") or "").split())
    assert getattr(result, "exit_code", 0) != 0, text
    assert CANARY not in text, text
    if names_the_command:
        assert COMMAND in text, text


def test_a_capsule_with_records_and_no_manifest_is_unredacted(killed: Path) -> None:
    assert holds_unredacted_streams(killed)


def test_recovery_ends_it(killed: Path) -> None:
    (killed / "recovered.json").write_text("{}")
    assert not holds_unredacted_streams(killed)


def test_a_manifest_means_the_main_scan_ran(store: Path) -> None:
    """The in-progress manifest is written after the scan, so its streams are redacted."""
    assert not holds_unredacted_streams(_capsule(store, RUN, manifest="marker"))


def test_empty_streams_hold_nothing_to_leak(tmp_path: Path) -> None:
    bare = tmp_path / "bare"
    bare.mkdir()
    (bare / "trace.jsonl").touch()
    assert not holds_unredacted_streams(bare)


def test_replay_turns_it_away(killed: Path) -> None:
    _assert_refused(runner.invoke(app, ["replay", str(killed)]), names_the_command=False)


def test_diff_turns_it_away(killed: Path, store: Path) -> None:
    other = _capsule(store, OTHER, manifest=None)
    _assert_refused(runner.invoke(app, ["diff", str(killed), str(other)]), names_the_command=False)


def test_export_evidence_refuses(killed: Path, tmp_path: Path) -> None:
    key, _public = generate_keypair(tmp_path / "keys")
    out = tmp_path / "bundle.zip"
    result = runner.invoke(
        app, ["export-evidence", str(killed), "--key", str(key), "--output", str(out)]
    )
    _assert_refused(result, names_the_command=True)
    assert not out.exists()


@pytest.mark.parametrize(
    ("lock", "legacy"),
    [(None, True), ("", False), ("detached\n", True)],
    ids=["no-lock-as-v0.122.0", "killed-here", "detached"],
)
def test_the_refusal_names_the_command_that_recovers_this_run(
    killed: Path, tmp_path: Path, lock: str | None, legacy: bool
) -> None:
    """Without ``--legacy`` recovery skips a run it cannot prove dead."""
    if lock is not None:
        (killed.parent / f".{killed.name}.capture.lock").write_text(lock)
    key, _public = generate_keypair(tmp_path / "keys")
    args = ["export-evidence", str(killed), "--key", str(key), "--output"]

    refused = runner.invoke(app, [*args, str(tmp_path / "a.zip")], terminal_width=400)
    said = " ".join(refused.output.replace("\u2502", " ").split())
    assert refused.exit_code != 0, said
    assert (f"{COMMAND} --legacy" in said) is legacy, said
    assert "try again" not in said, said
    assert "stays incomplete" in said, said

    recover = ["doctor", "--recover", "--capsules", str(killed.parent)]
    done = runner.invoke(app, [*recover, "--legacy"] if legacy else recover)
    assert f"recovered {RUN}" in done.output, done.output
    again = runner.invoke(app, [*args, str(tmp_path / "b.zip")])
    assert again.exit_code != 0, again.output  # what the message now says


@pytest.mark.skipif(sys.platform == "win32", reason="no run lock on Windows")
@pytest.mark.parametrize("held", [False, True], ids=["runner-gone", "still-captured"])
def test_the_refusal_names_legacy_while_the_workload_outlives_its_capture(
    killed: Path, tmp_path: Path, held: bool
) -> None:
    """``nova capture`` was killed and its workload's process group lives on.

    Recovery then asks for ``--legacy`` too. While the capture itself still runs, it does not:
    ``--legacy`` changes nothing there.
    """
    import fcntl

    lock = killed.parent / f".{killed.name}.capture.lock"
    lock.write_text(f"pgid {os.getpgid(0)}\n")
    recover = ["doctor", "--recover", "--capsules", str(killed.parent)]
    key, _public = generate_keypair(tmp_path / "keys")
    export = ["export-evidence", str(killed), "--key", str(key), "--output"]
    with lock.open() as handle:
        if held:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        refused = runner.invoke(app, [*export, str(tmp_path / "a.zip")], terminal_width=400)
        skipped = runner.invoke(app, recover)
        forced = runner.invoke(app, [*recover, "--legacy"])

    said = " ".join(refused.output.replace("\u2502", " ").split())
    assert refused.exit_code != 0, said
    assert (f"{COMMAND} --legacy" in said) is not held, said
    assert COMMAND in said, said
    assert f"recovered {RUN}" not in skipped.output, skipped.output
    assert (f"recovered {RUN}" in forced.output) is not held, forced.output


def test_export_rocrate_refuses(killed: Path, tmp_path: Path) -> None:
    out = tmp_path / "crate.zip"
    result = runner.invoke(app, ["export-rocrate", str(killed), "--output", str(out)])
    _assert_refused(result, names_the_command=True)
    assert not out.exists()


def test_export_c2pa_refuses(killed: Path, tmp_path: Path) -> None:
    out = tmp_path / "c2pa.json"
    result = runner.invoke(app, ["export-c2pa", str(killed), "--output", str(out)])
    _assert_refused(result, names_the_command=True)
    assert not out.exists()


def _named_after_the_secret(capsule: Path, *, locked: bool = True) -> None:
    """Records whose names are what a reader prints: model, tool. *locked*: a capture's lock
    file is beside the capsule, as a killed ``nova capture`` leaves it."""
    if locked:
        (capsule.parent / f".{capsule.name}.capture.lock").touch()
    (capsule / "model-calls.jsonl").write_text(json.dumps({
        "model_call_id": "m1", "gen_ai.request.model": CANARY, "gen_ai.system": "openai",
        "gen_ai.usage.input_tokens": 1, "gen_ai.usage.output_tokens": 1,
    }) + "\n")
    (capsule / "tool-calls.jsonl").write_text(json.dumps({
        "tool_call_id": "t1", "tool_name": CANARY, "arguments": {},
    }) + "\n")


@pytest.mark.parametrize(
    "args",
    [
        pytest.param(["graph", "agent", "{capsule}"], id="graph-agent"),
        pytest.param(["cost", "estimate", "{capsule}"], id="cost-estimate"),
        pytest.param(["kg", "ingest", "{capsule}", "--path", "{tmp}/kg.kuzu"], id="kg-ingest"),
        pytest.param(
            ["eval", "offline", "--capsule", "{capsule}", "--check", "coverage",
             "--declared-tools", "a", "--json"],
            id="eval-offline",
        ),
    ],
)
def test_a_reader_that_opens_a_directory_refuses(
    killed: Path, tmp_path: Path, args: list[str]
) -> None:
    _named_after_the_secret(killed)
    filled = [a.format(capsule=killed, tmp=tmp_path) for a in args]
    result = runner.invoke(app, filled, terminal_width=400)
    said = " ".join(result.output.replace("│", " ").split())
    assert result.exit_code != 0, said
    assert CANARY not in said, said
    assert "doctor --recover" in said, said


def test_a_bulk_kg_ingest_skips_it_and_says_so(
    killed: Path, store: Path, tmp_path: Path
) -> None:
    _named_after_the_secret(killed)
    result = runner.invoke(
        app,
        ["kg", "ingest", "--all", "--capsule-dir", str(store), "--path", str(tmp_path / "kg")],
        terminal_width=400,
    )
    assert CANARY not in result.output, result.output
    assert "0 events ingested" in " ".join(result.output.split()), result.output


def test_a_directory_no_capture_wrote_is_still_read(killed: Path) -> None:
    """Records with no manifest and no lock: these readers accept them, as before."""
    _named_after_the_secret(killed, locked=False)
    result = runner.invoke(app, ["graph", "agent", str(killed)])
    assert result.exit_code == 0, result.output


def test_serve_does_not_find_it(killed: Path, store: Path) -> None:
    client = TestClient(create_app(token=TOKEN, capsule_dir=store, static_dir=None))
    headers = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}
    for route in (f"/api/runs/{RUN}", f"/api/runs/{RUN}/file/model-calls.jsonl"):
        response = client.get(route, headers=headers)
        assert response.status_code == 404, response.text
        assert CANARY not in response.text
