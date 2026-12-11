"""``nova capture-ui`` with a facet that is present but malformed.

The reader returned ``None`` for a facet that failed validation, the same as for
an absent one, so ``verify --strict`` on an edited ``ui_observations`` facet said
"No ui_observations facet to verify." and exited 0, and ``show`` said the capsule
had no computer-use evidence.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml
from typer.testing import CliRunner

from novafabric.capture.ui import UiRecorder, attach_facet

runner = CliRunner()


def run(*args: str) -> Any:
    from novafabric.cli.main import app

    return runner.invoke(app, ["capture-ui", *args])


def a_capsule(tmp_path: Path, *, break_observations: bool, break_actions: bool = False) -> Path:
    capsule = tmp_path / "run_1"
    (capsule / "outputs").mkdir(parents=True)
    shot = b"\x89PNG\r\n\x1a\nshot"
    (capsule / "outputs" / "shot.png").write_bytes(shot)
    rec = UiRecorder(capture_raw=True)
    rec.record_action("navigate", url="https://example.test/cart")
    rec.record_observation("screenshot", shot, blob_ref="outputs/shot.png")
    manifest: dict[str, Any] = {"run_id": "run_1"}
    attach_facet(manifest, rec.actions_facet())
    attach_facet(manifest, rec.observations_facet())
    if break_observations:
        # An edit that drops the recorded hash of the stored screenshot.
        del manifest["facets"]["ui_observations"]["observations"][0]["content_hash"]
    if break_actions:
        manifest["facets"]["ui_actions"]["actions"] = "gone"
    (capsule / "capsule.yaml").write_text(yaml.safe_dump(manifest, sort_keys=False))
    return capsule


def test_verify_strict_fails_a_malformed_observations_facet(tmp_path: Path) -> None:
    result = run("verify", "--capsule", str(a_capsule(tmp_path, break_observations=True)),
                 "--strict")
    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit)
    assert "No ui_observations facet" not in result.output
    assert "content_hash" in result.stderr


def test_verify_without_strict_also_refuses_to_call_it_absent(tmp_path: Path) -> None:
    result = run("verify", "--capsule", str(a_capsule(tmp_path, break_observations=True)))
    assert result.exit_code == 2, result.output
    assert "cannot verify" in result.stderr


def test_verify_json_names_the_problem(tmp_path: Path) -> None:
    result = run("verify", "--capsule", str(a_capsule(tmp_path, break_observations=True)),
                 "--json")
    assert result.exit_code == 2
    body = json.loads(result.stdout)
    assert body["ui_observations"] is None
    assert "facets.ui_observations" in body["error"]


def test_verify_a_well_formed_facet_is_unchanged(tmp_path: Path) -> None:
    result = run("verify", "--capsule", str(a_capsule(tmp_path, break_observations=False)),
                 "--strict")
    assert result.exit_code == 0, result.output
    assert "0 unresolved" in result.output


def test_show_reports_the_malformed_facet_and_still_shows_the_other(tmp_path: Path) -> None:
    result = run("show", "--capsule", str(a_capsule(tmp_path, break_observations=True)))
    assert result.exit_code == 0, result.output  # a reader keeps its normal exit (A26)
    assert "No computer-use evidence" not in result.output
    assert "facets.ui_observations is malformed" in result.stderr
    assert "ui_actions v0.1.0" in result.stdout


def test_show_with_both_facets_malformed_never_says_there_is_no_evidence(
    tmp_path: Path,
) -> None:
    capsule = a_capsule(tmp_path, break_observations=True, break_actions=True)
    result = run("show", "--capsule", str(capsule))
    assert result.exit_code == 0
    assert "No computer-use evidence" not in result.output
    assert "facets.ui_actions" in result.stderr
    assert "facets.ui_observations" in result.stderr


def test_show_json_carries_the_errors(tmp_path: Path) -> None:
    result = run("show", "--capsule", str(a_capsule(tmp_path, break_observations=True)),
                 "--json")
    assert result.exit_code == 0
    body = json.loads(result.stdout)
    assert body["ui_observations"] is None
    assert body["ui_actions"]["actions"][0]["kind"] == "navigate"
    assert any("facets.ui_observations" in e for e in body["errors"])
