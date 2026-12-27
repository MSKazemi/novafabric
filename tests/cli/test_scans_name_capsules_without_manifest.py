"""A scan of the capsule root says why it left a folder out.

``aibom generate --all`` / ``aibom status``, ``annotate queue populate`` and a parent-folder
``lineage emit-openlineage`` pick capsules by their ``capsule.yaml``. A folder that holds
capsule records and none is named. It fails the command, as in ``lineage import``, unless its
capture still holds the run lock.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner, Result

from novafabric.capture import _run_lock
from novafabric.cli.main import app

runner = CliRunner()

GOOD = "01HXAY7M5JZ8R7K4P9DPBYK2WA"
LOST = "01HXAY7M5JZ8R7K4P9DPBYK2WB"
LIVE = "01HXAY7M5JZ8R7K4P9DPBYK2WC"


def _good(root: Path) -> Path:
    capsule = root / GOOD
    capsule.mkdir(parents=True)
    manifest = {
        "run_id": GOOD,
        "command": ["true"],
        "created_at": "2026-05-08T12:00:00.000000Z",
        "finished_at": "2026-05-08T12:01:00.000000Z",
        "exit_code": 0,
        "status": "success",
    }
    (capsule / "capsule.yaml").write_text(yaml.dump(manifest))
    (capsule / "lineage.jsonl").write_text("")
    return capsule


def _lost(root: Path, holds: str = "trace.jsonl") -> None:
    """A folder with capsule records and no capsule.yaml: a stopped capture, or damage."""
    capsule = root / LOST
    capsule.mkdir(parents=True)
    if holds == ".seal":
        (capsule / holds).mkdir()
    else:
        (capsule / holds).write_text("")


@pytest.fixture()
def live(tmp_path: Path) -> Iterator[None]:
    """A capture that still holds its run lock, in each root a test uses."""
    if not _run_lock.supported():
        pytest.skip("needs the capture run lock")
    held = []
    for root in (tmp_path / "capsules", tmp_path / "runs"):
        (root / LIVE).mkdir(parents=True)
        (root / LIVE / "trace.jsonl").write_text("")
        held.append((root, _run_lock.take(root, LIVE)))
    yield
    for root, fd in held:
        _run_lock.release(root, LIVE, fd)


def _said(result: Result) -> str:
    return " ".join(result.output.split())


@pytest.fixture()
def root(tmp_path: Path) -> Path:
    root = tmp_path / "capsules"
    root.mkdir(exist_ok=True)
    _good(root)
    # Plainly not capsules: they stay ignored.
    (root / "empty").mkdir()
    (root / "notes").mkdir()
    (root / "notes" / "readme.txt").write_text("x")
    return root


# -- aibom ------------------------------------------------------------------


def _generate_all(root: Path) -> Result:
    return runner.invoke(app, ["aibom", "generate", "--all", "--capsules-dir", str(root)])


def _status(root: Path) -> str:
    result = runner.invoke(app, ["aibom", "status", "--capsules-dir", str(root)])
    assert result.exit_code == 0, result.output
    return _said(result)


@pytest.mark.parametrize("holds", ["trace.jsonl", "lineage.jsonl", ".seal"])
def test_generate_all_names_a_folder_without_manifest_and_fails(root: Path, holds: str) -> None:
    _lost(root, holds)
    result = _generate_all(root)
    assert result.exit_code == 1, result.output
    said = _said(result)
    assert f"{LOST} holds capsule records but no capsule.yaml" in said
    assert "1 written" in said and "1 failed" in said
    assert "empty" not in said and "notes" not in said
    assert (root / GOOD / "aibom.json").is_file()


def test_generate_all_names_a_running_capture_and_succeeds(live: None, root: Path) -> None:
    result = _generate_all(root)
    assert result.exit_code == 0, result.output
    said = _said(result)
    assert f"{LIVE}: capture running" in said
    assert "0 failed" in said


def test_coverage_is_not_complete_with_a_folder_left_out(root: Path) -> None:
    _generate_all(root)
    _lost(root)
    said = _status(root)
    assert "1/2" in said and "(complete)" not in said
    assert LOST in said
    assert "missing AIBOM" not in said


def test_coverage_names_a_running_capture_without_counting_it(live: None, root: Path) -> None:
    _generate_all(root)
    said = _status(root)
    assert "1/1 (complete)" in said
    assert f"{LIVE}: capture running" in said


# -- annotate queue populate ------------------------------------------------


@pytest.fixture()
def queue(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "nfhome"))
    for args in (
        ["eval", "score", "config", "add", "--name", "factuality",
         "--value-type", "boolean", "--description", "Is it factual?"],
        ["annotate", "queue", "create", "--name", "q1", "--criteria", "factuality"],
    ):
        result = runner.invoke(app, args)
        assert result.exit_code == 0, result.output
    return "q1"


def _populate(queue: str, root: Path, *extra: str) -> Result:
    return runner.invoke(
        app, ["annotate", "queue", "populate", queue, "--capsule-dir", str(root), *extra]
    )


def test_populate_enqueues_the_rest_names_the_folder_left_out_and_fails(
    queue: str, root: Path
) -> None:
    _lost(root)
    result = _populate(queue, root, "--json")
    assert result.exit_code == 1, result.output
    summary = json.loads(result.stdout)
    assert summary["added"] == 1
    assert summary["folders_without_capsule_yaml"] == [LOST]
    assert "folders_with_running_capture" not in summary
    assert f"{LOST} holds capsule records but no capsule.yaml" in result.stderr


def test_populate_names_a_running_capture_and_succeeds(
    live: None, queue: str, root: Path
) -> None:
    result = _populate(queue, root, "--json")
    assert result.exit_code == 0, result.output
    summary = json.loads(result.stdout)
    assert summary["added"] == 1
    assert summary["folders_with_running_capture"] == [LIVE]
    assert "folders_without_capsule_yaml" not in summary
    again = _populate(queue, root)
    assert again.exit_code == 0, again.output
    assert f"{LIVE}: capture running" in " ".join(again.stderr.split())


def test_populate_of_whole_capsules_keeps_its_summary_keys(queue: str, root: Path) -> None:
    result = _populate(queue, root, "--json")
    assert result.exit_code == 0, result.output
    assert set(json.loads(result.stdout)) == {
        "queue", "scanned", "matched", "added",
        "skipped_existing", "skipped_sample", "dry_run",
    }


# -- lineage emit-openlineage ------------------------------------------------


def _emit(root: Path, out: Path) -> Result:
    return runner.invoke(
        app, ["lineage", "emit-openlineage", str(root), "--output", str(out)]
    )


@pytest.mark.parametrize("good", [True, False])
def test_emit_openlineage_emits_the_rest_names_the_folder_left_out_and_fails(
    tmp_path: Path, good: bool
) -> None:
    runs = tmp_path / "runs"
    runs.mkdir()
    if good:
        _good(runs)
    _lost(runs)
    out = tmp_path / "events.ndjson"
    result = _emit(runs, out)
    assert result.exit_code == 1, result.output
    assert f"{LOST} holds capsule records but no capsule.yaml" in result.stderr
    assert out.exists() is good


@pytest.mark.parametrize("good", [True, False])
def test_emit_openlineage_names_a_running_capture_and_succeeds(
    live: None, tmp_path: Path, good: bool
) -> None:
    runs = tmp_path / "runs"
    if good:
        _good(runs)
    out = tmp_path / "events.ndjson"
    result = _emit(runs, out)
    assert result.exit_code == 0, result.output
    assert f"{LIVE}: capture running" in result.stderr
    assert out.exists() is good
    # Events go to stdout by default: the notice must not be among them.
    piped = runner.invoke(app, ["lineage", "emit-openlineage", str(runs), "--output", "-"])
    assert LIVE not in piped.stdout


# -- capsule.json and unreadable folders --------------------------------------


def _distributed(root: Path, *, sealed: bool = False) -> None:
    """What ``capsule/writer.py`` commits: capsule.json and lineage.jsonl, no capsule.yaml."""
    capsule = root / LOST
    capsule.mkdir(parents=True)
    (capsule / "capsule.json").write_text(json.dumps({"run_id": LOST}))
    (capsule / "lineage.jsonl").write_text("")
    if sealed:  # capsule.yaml of a sealed capsule, renamed
        (capsule / ".seal").mkdir()


def test_a_distributed_capsule_is_not_damage(root: Path, tmp_path: Path) -> None:
    _generate_all(root)
    _distributed(root)
    for result in (
        runner.invoke(app, ["lineage", "import", str(root)]),
        _emit(root, tmp_path / "events.ndjson"),
        _generate_all(root),
    ):
        assert result.exit_code == 0, result.output
        assert LOST not in result.output
    assert "1/1 (complete)" in _status(root)


def test_a_capture_with_its_manifest_renamed_is_named(root: Path, tmp_path: Path) -> None:
    """Capture streams beside capsule.json: a capture that lost its manifest, not a distributed one."""
    _distributed(root)
    (root / LOST / "trace.jsonl").write_text("")

    result = _generate_all(root)

    assert result.exit_code == 1, _said(result)
    assert LOST in _said(result)


def test_a_sealed_folder_with_only_capsule_json_is_named(root: Path, tmp_path: Path) -> None:
    _distributed(root, sealed=True)
    for result in (
        runner.invoke(app, ["lineage", "import", str(root)]),
        _emit(root, tmp_path / "events.ndjson"),
        _generate_all(root),
    ):
        assert result.exit_code == 1, result.output
        assert LOST in result.output
    assert "(complete)" not in _status(root)


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions")
@pytest.mark.parametrize("command", ["import", "emit-openlineage"])
def test_an_unreadable_folder_is_named_and_the_rest_is_handled(
    root: Path, tmp_path: Path, command: str
) -> None:
    locked = root / LOST
    locked.mkdir()
    (locked / "trace.jsonl").write_text("")
    locked.chmod(0o600)  # listed, but nothing inside can be looked at
    try:
        if os.access(locked / "trace.jsonl", os.F_OK):
            pytest.skip("this user can look into any folder")
        args = ["lineage", command, str(root)]
        if command == "emit-openlineage":
            args += ["--output", str(tmp_path / "events.ndjson")]
        result = runner.invoke(app, args)
    finally:
        locked.chmod(0o700)
    assert result.exit_code == 1, result.output
    assert f"{LOST} cannot be read" in result.stderr
    if command == "import":
        assert f"indexed {GOOD}" in result.output
    else:
        assert (tmp_path / "events.ndjson").is_file()


def test_a_run_id_cannot_forge_a_line_of_the_copy_warning(tmp_path: Path) -> None:
    forged = "a\nok indexed FAKE"
    runs = tmp_path / "runs"
    for folder in (forged, "zcopy"):
        capsule = runs / folder
        capsule.mkdir(parents=True)
        (capsule / "capsule.yaml").write_text(yaml.dump({"run_id": forged}))
        (capsule / "lineage.jsonl").write_text("")
    result = runner.invoke(app, ["lineage", "import", str(runs)])
    assert not any(line.startswith("ok indexed FAKE") for line in result.output.splitlines())
    # The whole warning, past the 80 characters a short value is cut at.
    assert "which is in the same directory" in " ".join(result.output.split())
