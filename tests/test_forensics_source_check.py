"""ADR-0155 D1 — ``nova forensics timeline`` checks the capsules its records cite.

The bug: the timeline printed "NovaFabric reconstructs this timeline from sealed evidence" while
it only ordered the records of a hand-written JSON document. No capsule was opened; a document
naming capsules that do not exist, or whose seal is broken, rendered exactly like one collected
from sealed evidence.

The fix has two halves, both tested here:

1. the honesty line no longer claims sealed evidence, and every output says whether the cited
   capsules were checked (``source_checks`` is ``None`` when they were not);
2. ``--capsule-root`` verifies the seal of each cited capsule offline, from the capsule alone,
   and reports every outcome; ``--require-verified`` turns any unverified capsule into exit 1.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from mcp_evidence_server.conftest import seal, write_capsule
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.forensics.source_check import (
    MAX_SOURCE_CHECKS,
    SourceCheck,
    check_sources,
    unverified_gaps,
)
from novafabric.forensics.timeline import HONESTY_LINE, merge_timeline

runner = CliRunner()


def _doc(*capsules: str) -> dict:
    return {
        "incident_id": "INC-7",
        "events": [
            {"ts": f"2026-12-10T10:00:0{i}Z", "source_capsule": name, "seq": 0, "kind": "run"}
            for i, name in enumerate(capsules)
        ],
    }


def _write_doc(tmp_path: Path, doc: dict) -> Path:
    path = tmp_path / "incident.json"
    path.write_text(json.dumps(doc))
    return path


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """A capsule root holding one sealed capsule ``good`` and one unsealed ``plain``."""
    directory = tmp_path / "capsules"
    directory.mkdir()
    seal(write_capsule(directory, "good"), tmp_path / "seal-work")
    write_capsule(directory, "plain")
    return directory


def _tamper(capsule: Path) -> None:
    calls = capsule / "model-calls.jsonl"
    calls.write_text(calls.read_text().replace("PLEASE", "PLEASE-EDITED"))


# ── the honesty line ─────────────────────────────────────────────────────────


def test_honesty_line_no_longer_claims_sealed_evidence() -> None:
    assert "from sealed evidence" not in HONESTY_LINE
    assert "source_checks" in HONESTY_LINE
    # what it must still disclaim
    assert "does not establish causation" in HONESTY_LINE


def test_merge_without_checks_says_nothing_was_checked() -> None:
    timeline = merge_timeline("INC-1", _doc("a")["events"])
    assert timeline.source_checks is None


def test_merge_sorts_checks_by_capsule() -> None:
    checks = [SourceCheck(capsule="b", status="missing"), SourceCheck(capsule="a", status="verified")]
    timeline = merge_timeline("INC-1", [], source_checks=checks)
    assert [c.capsule for c in timeline.source_checks or []] == ["a", "b"]


# ── check_sources, against real sealed capsules ──────────────────────────────


def test_sealed_capsule_verifies(root: Path) -> None:
    [check] = check_sources(["good"], root)
    assert check == SourceCheck(capsule="good", status="verified")


def test_tampered_capsule_fails(root: Path) -> None:
    _tamper(root / "good")
    [check] = check_sources(["good"], root)
    assert check.status == "failed"
    assert check.detail  # the verifier's first error, not an empty reason


def test_unsealed_capsule_is_unsealed(root: Path) -> None:
    [check] = check_sources(["plain"], root)
    assert check.status == "unsealed"


def test_missing_capsule_is_missing(root: Path) -> None:
    [check] = check_sources(["never-captured"], root)
    assert check.status == "missing"


@pytest.mark.parametrize("name", ["../good", "a/b", "..", "", "."])
def test_unsafe_name_is_refused_not_resolved(root: Path, name: str) -> None:
    [check] = check_sources([name], root)
    assert check.status == "unsafe-name"


def test_symlinked_capsule_is_not_followed(root: Path, tmp_path: Path) -> None:
    (root / "alias").symlink_to(root / "good", target_is_directory=True)
    [check] = check_sources(["alias"], root)
    assert check.status == "unsafe-name"


def test_linked_seal_dir_is_refused(root: Path, tmp_path: Path) -> None:
    capsule = write_capsule(root, "linked")
    (capsule / ".seal").symlink_to(root / "good" / ".seal", target_is_directory=True)
    [check] = check_sources(["linked"], root)
    assert check.status == "failed"
    assert check.detail == ".seal is a link or not a directory"


def test_a_file_named_like_a_capsule_fails(root: Path) -> None:
    (root / "flat").write_text("not a capsule")
    [check] = check_sources(["flat"], root)
    assert check.status == "failed"


def test_verifier_called_once_per_distinct_capsule(tmp_path: Path) -> None:
    for name in ("x", "y"):
        (tmp_path / name / ".seal").mkdir(parents=True)
    calls: list[str] = []

    def verifier(path: Path) -> tuple[bool, str | None]:
        calls.append(path.name)
        return path.name == "x", None if path.name == "x" else "bad signature"

    checks = check_sources(["y", "x", "x", "y", "x"], tmp_path, verifier=verifier)
    assert calls == ["x", "y"]
    assert [(c.capsule, c.status, c.detail) for c in checks] == [
        ("x", "verified", None),
        ("y", "failed", "bad signature"),
    ]


def test_verifier_exception_is_a_failed_check_not_a_crash(tmp_path: Path) -> None:
    (tmp_path / "x" / ".seal").mkdir(parents=True)

    def verifier(path: Path) -> tuple[bool, str | None]:
        raise RuntimeError("boom")

    [check] = check_sources(["x"], tmp_path, verifier=verifier)
    assert check.status == "failed"
    assert check.detail == "verification error: RuntimeError"


def test_checks_past_the_limit_are_reported_not_dropped(tmp_path: Path) -> None:
    calls: list[str] = []

    def verifier(path: Path) -> tuple[bool, str | None]:
        calls.append(path.name)
        return True, None

    for name in ("a", "b", "c"):
        (tmp_path / name / ".seal").mkdir(parents=True)
    checks = check_sources(["c", "b", "a"], tmp_path, verifier=verifier, limit=2)
    assert calls == ["a", "b"]
    assert [(c.capsule, c.status) for c in checks] == [
        ("a", "verified"),
        ("b", "verified"),
        ("c", "not-checked"),
    ]
    assert MAX_SOURCE_CHECKS == 1000


def test_unverified_gaps_name_every_unverified_capsule() -> None:
    checks = [
        SourceCheck(capsule="a", status="verified"),
        SourceCheck(capsule="b", status="missing", detail="no capsule named 'b'"),
        SourceCheck(capsule="c", status="unsealed"),
    ]
    assert unverified_gaps(checks) == [
        "source capsule b: missing (no capsule named 'b')",
        "source capsule c: unsealed",
    ]


# ── the CLI ──────────────────────────────────────────────────────────────────


def test_without_capsule_root_output_says_not_checked(tmp_path: Path) -> None:
    doc = _write_doc(tmp_path, _doc("anything"))
    res = runner.invoke(app, ["forensics", "timeline", str(doc)])
    assert res.exit_code == 0, res.output
    assert "Source capsules: not checked" in res.output
    payload = json.loads(
        runner.invoke(app, ["forensics", "timeline", str(doc), "--json"]).output
    )
    assert payload["source_checks"] is None


def test_capsule_root_reports_each_outcome_and_gaps(root: Path, tmp_path: Path) -> None:
    doc = _write_doc(tmp_path, _doc("good", "plain", "ghost"))
    res = runner.invoke(
        app, ["forensics", "timeline", str(doc), "--capsule-root", str(root), "--json"]
    )
    assert res.exit_code == 0, res.output  # fail-open: unverified sources do not fail the render
    payload = json.loads(res.output)
    assert [(c["capsule"], c["status"]) for c in payload["source_checks"]] == [
        ("ghost", "missing"),
        ("good", "verified"),
        ("plain", "unsealed"),
    ]
    assert "source capsule ghost: missing (no capsule named 'ghost')" in payload["gaps"]
    assert "source capsule plain: unsealed (no .seal/ directory)" in payload["gaps"]
    assert not any("good" in gap for gap in payload["gaps"])
    # the records are still all rendered: checking sources never drops an event
    assert len(payload["events"]) == 3


def test_capsule_root_text_output_counts_verified(root: Path, tmp_path: Path) -> None:
    doc = _write_doc(tmp_path, _doc("good", "ghost"))
    res = runner.invoke(app, ["forensics", "timeline", str(doc), "--capsule-root", str(root)])
    assert res.exit_code == 0, res.output
    assert "Source capsules: 1 of 2 verified." in res.output
    assert "ghost: missing" in res.output
    assert "good: verified" in res.output


def test_require_verified_exits_one_on_a_tampered_capsule(root: Path, tmp_path: Path) -> None:
    doc = _write_doc(tmp_path, _doc("good"))
    args = ["forensics", "timeline", str(doc), "--capsule-root", str(root), "--require-verified"]
    assert runner.invoke(app, args).exit_code == 0
    _tamper(root / "good")
    res = runner.invoke(app, [*args, "--json"])
    assert res.exit_code == 1
    assert json.loads(res.output)["source_checks"][0]["status"] == "failed"


def test_require_verified_needs_capsule_root(tmp_path: Path) -> None:
    doc = _write_doc(tmp_path, _doc("good"))
    res = runner.invoke(app, ["forensics", "timeline", str(doc), "--require-verified"])
    assert res.exit_code == 2


def test_capsule_root_must_be_a_directory(tmp_path: Path) -> None:
    doc = _write_doc(tmp_path, _doc("good"))
    res = runner.invoke(
        app, ["forensics", "timeline", str(doc), "--capsule-root", str(tmp_path / "nope")]
    )
    assert res.exit_code == 2


def test_check_does_not_write_into_the_capsule_root(root: Path, tmp_path: Path) -> None:
    before = sorted((p.relative_to(root), p.stat().st_size) for p in root.rglob("*"))
    doc = _write_doc(tmp_path, _doc("good", "plain"))
    runner.invoke(app, ["forensics", "timeline", str(doc), "--capsule-root", str(root)])
    after = sorted((p.relative_to(root), p.stat().st_size) for p in root.rglob("*"))
    assert before == after
