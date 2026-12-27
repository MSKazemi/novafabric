"""root-cause reads the outcome of captured runs from their capsules.

The graph is built by the capture writer, whose run nodes hold only the run id.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.cli.lineage import lineage_app
from novafabric.lineage._importer import index_capsule_lineage
from novafabric.lineage._store import LineageStore
from novafabric.lineage._types import LineageEdge
from novafabric.lineage._writer import LineageWriter
from novafabric.lineage.analytics import root_cause
from novafabric.lineage.analytics.root_cause import rank_root_causes

_FAILED: dict[str, Any] = {"status": "failure", "exit_code": 1, "error": {"type": "TimeoutError"}}


def _capture(tmp_path: Path, run_id: str, manifest: dict[str, Any]) -> Path:
    capsule = tmp_path / "caps" / run_id
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text(json.dumps({"run_id": run_id, **manifest}))
    writer = LineageWriter(capsule, run_id)
    writer.write(writer.infer())
    index_capsule_lineage(capsule, db_path=tmp_path / "registry.db")
    return capsule


def _replay(of: str) -> dict[str, Any]:
    return {"status": "failure", "replay_of_run_id": of}


def _store(tmp_path: Path) -> LineageStore:
    return LineageStore(db_path=tmp_path / "registry.db")


def test_failed_upstream_run_is_responsible(tmp_path: Path) -> None:
    _capture(tmp_path, "A", _FAILED)
    _capture(tmp_path, "B", _replay("A"))
    report = rank_root_causes(_store(tmp_path), "B", capsule_dir=tmp_path / "caps")
    assert report.responsible is not None
    assert report.responsible.ref == "A"
    assert "error signal: TimeoutError" in report.responsible.signals
    assert report.unchecked_runs == []


def test_failed_sibling_counts_towards_correlation(tmp_path: Path) -> None:
    _capture(tmp_path, "A", _FAILED)
    _capture(tmp_path, "B", _replay("A"))
    _capture(tmp_path, "C", _replay("A"))
    report = rank_root_causes(_store(tmp_path), "B", capsule_dir=tmp_path / "caps")
    assert "appears in provenance of 1 other failed run(s)" in report.suspects[0].signals


def test_correlation_says_when_capsules_were_left_unread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _capture(tmp_path, "A", _FAILED)
    _capture(tmp_path, "B", _replay("A"))
    monkeypatch.setattr(root_cause, "_MAX_CORRELATION_CAPSULES", 1)
    report = rank_root_causes(_store(tmp_path), "B", capsule_dir=tmp_path / "caps")
    assert any("Only 1 capsules were read" in note for note in report.notes)


def test_successful_upstream_run_was_checked(tmp_path: Path) -> None:
    _capture(tmp_path, "A", {"status": "success"})
    _capture(tmp_path, "B", _replay("A"))
    report = rank_root_causes(_store(tmp_path), "B", capsule_dir=tmp_path / "caps")
    assert report.responsible is None
    assert report.unchecked_runs == []
    assert any("No upstream node carries an error signal" in n for n in report.notes)


@pytest.mark.parametrize("manifest", [None, "{}", "status: [", "run_id: other\nstatus: failure"])
def test_unknown_outcome_is_reported_as_not_checked(
    tmp_path: Path, manifest: str | None
) -> None:
    upstream = _capture(tmp_path, "A", _FAILED)
    _capture(tmp_path, "B", _replay("A"))
    if manifest is None:
        (upstream / "capsule.yaml").unlink()
    else:
        (upstream / "capsule.yaml").write_text(manifest)
    report = rank_root_causes(_store(tmp_path), "B", capsule_dir=tmp_path / "caps")
    assert report.responsible is None
    assert report.unchecked_runs == ["A"]
    assert any("not checked" in n for n in report.notes)
    assert not any("No upstream node carries" in n for n in report.notes)


def test_run_id_that_is_a_path_is_not_read(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "capsule.yaml").write_text(
        json.dumps({"run_id": "../outside", "status": "failure"})
    )
    _capture(tmp_path, "B", _replay("../outside"))
    report = rank_root_causes(_store(tmp_path), "B", capsule_dir=tmp_path / "caps")
    assert report.responsible is None
    assert report.unchecked_runs == ["../outside"]


def test_cli_without_capsule_dir_says_not_checked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _capture(tmp_path, "A", _FAILED)
    _capture(tmp_path, "B", _replay("A"))
    monkeypatch.setenv("NOVAFABRIC_DB_PATH", str(tmp_path / "registry.db"))
    result = CliRunner().invoke(lineage_app, ["root-cause", "B"])
    assert result.exit_code == 0, result.output
    assert "not checked" in result.output
    assert "No error signal upstream" not in result.output


def _outside(folder: Path, run_id: str) -> Path:
    folder.mkdir(parents=True)
    (folder / "capsule.yaml").write_text(json.dumps({"run_id": run_id, "status": "failure"}))
    return folder


def _spy_attribution(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """Record the directories step attribution is asked to read."""
    read: list[Path] = []
    real = root_cause.attribute_failure

    def spy(capsule_dir: Path, **kwargs: Any) -> Any:
        read.append(capsule_dir)
        return real(capsule_dir, **kwargs)

    monkeypatch.setattr(root_cause, "attribute_failure", spy)
    return read


def _imported_failure(tmp_path: Path, upstream: str) -> LineageStore:
    """B replayed from *upstream*, whose node says it failed, as imported lineage may."""
    store = _store(tmp_path)
    store.insert_edge(
        LineageEdge(
            edge_type="replayed_from",
            source={"kind": "run", "run_id": "B"},
            target={"kind": "run", "run_id": upstream, "status": "failed"},
            confidence="declared",
            capsule_run_id="B",
        )
    )
    return store


@pytest.mark.parametrize(
    "run_id", ["../outside", "a/../../outside", "{tmp}/outside", "..", "a\\b"]
)
def test_attribution_does_not_read_a_run_id_that_is_not_a_plain_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, run_id: str
) -> None:
    ref = run_id.format(tmp=tmp_path)
    _outside(tmp_path / "outside", ref)
    (tmp_path / "caps" / "a").mkdir(parents=True)
    read = _spy_attribution(monkeypatch)
    report = rank_root_causes(
        _imported_failure(tmp_path, ref), "B", capsule_dir=tmp_path / "caps"
    )
    assert read == []
    assert report.responsible is not None
    assert report.unchecked_runs == [ref]
    assert any("was not read" in note for note in report.notes)


@pytest.mark.parametrize("linked", ["directory", "manifest"])
@pytest.mark.parametrize("node_says_failed", [False, True])
def test_a_link_in_the_capsule_dir_is_not_followed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, linked: str, node_says_failed: bool
) -> None:
    outside = _outside(tmp_path / "outside", "A")
    caps = tmp_path / "caps"
    caps.mkdir()
    if linked == "directory":
        (caps / "A").symlink_to(outside, target_is_directory=True)
    else:
        (caps / "A").mkdir()
        (caps / "A" / "capsule.yaml").symlink_to(outside / "capsule.yaml")
    if node_says_failed:
        store = _imported_failure(tmp_path, "A")
    else:
        _capture(tmp_path / "source", "B", _replay("A"))
        store = LineageStore(db_path=tmp_path / "source" / "registry.db")
    read = _spy_attribution(monkeypatch)
    report = rank_root_causes(store, "B", capsule_dir=caps)
    assert read == []
    assert report.unchecked_runs == ["A"]
    assert (report.responsible is not None) is node_says_failed


def test_attribution_reads_a_plain_run_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _outside(tmp_path / "caps" / "A", "A")
    read = _spy_attribution(monkeypatch)
    report = rank_root_causes(
        _imported_failure(tmp_path, "A"), "B", capsule_dir=tmp_path / "caps"
    )
    assert read == [tmp_path / "caps" / "A"]
    assert report.unchecked_runs == []


def test_the_note_counts_a_refused_responsible_run(tmp_path: Path) -> None:
    store = _imported_failure(tmp_path, "../refused")
    store.insert_edge(
        LineageEdge(
            edge_type="replayed_from",
            source={"kind": "run", "run_id": "B"},
            target={"kind": "run", "run_id": "no-capsule"},
            confidence="declared",
            capsule_run_id="B",
        )
    )
    report = rank_root_causes(store, "B", capsule_dir=tmp_path / "caps")
    assert report.unchecked_runs == ["../refused", "no-capsule"]
    assert any(note.startswith("2 upstream run(s)") for note in report.notes)
