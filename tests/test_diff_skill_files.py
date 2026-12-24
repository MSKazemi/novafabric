"""``nova diff`` says when a skill file differs, also under the same registry version.

It is information: no count, verdict or exit code changes. A file without a digest
is "not known", never "same" and never "changed".
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from jsonschema import Draft202012Validator
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.diff import DiffEngine

ROOT = Path(__file__).resolve().parents[1]
SCHEMAS = ["src/novafabric/schemas/diff-report.schema.json", "schemas/diff-report.schema.json"]
ONE, TWO = "sha256:" + "1" * 64, "sha256:" + "2" * 64


def _asset(version: str = "1", *, name: str = "inspect") -> dict[str, Any]:
    return {
        "asset_ref": f"{name}@{version}",
        "resolution": {
            "asset_type": "prompt",
            "asset_name": name,
            "resolved_version": version,
            "resolved_content_hash": "sha256:" + version * 64,
        },
    }


def _skill(
    digest: str | None, status: str = "match", *, version: str = "1", name: str = "inspect"
) -> dict[str, Any]:
    check = {"status": status, "signature": "none"}
    if digest is not None:
        check["file_sha256"] = digest
    return {**_asset(version, name=name), "skill_check": check}


def _capsule(root: Path, run_id: str, *records: dict[str, Any]) -> Path:
    capsule = root / run_id
    (capsule / "outputs").mkdir(parents=True)
    (capsule / "capsule.yaml").write_text(yaml.dump({"run_id": run_id, "status": "success"}))
    (capsule / "model-calls.jsonl").write_text("")
    (capsule / "tool-calls.jsonl").write_text("")
    (capsule / "assets.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records))
    return capsule


def _nova(*args: object) -> Any:
    return CliRunner().invoke(app, ["diff", *map(str, args)])


def test_a_changed_file_under_the_same_version_is_said_and_fails_nothing(tmp_path: Path) -> None:
    a = _capsule(tmp_path, "A", _skill(ONE))
    b = _capsule(tmp_path, "B", _skill(TWO, "changed"))

    text = _nova(a, b, "--assert-no-regressions")
    assert text.exit_code == 0, text.output
    assert "Skill files (information, not counted):" in text.output
    assert (
        "prompt:inspect: sha256:111111111111 (match) → sha256:222222222222 (changed)"
        in text.output
    )
    assert "changed=0" in text.output
    assert "No differences found in the runs; a skill file differs." in text.output

    result = _nova(a, b, "--assert-no-regressions", "--output-format", "json")
    assert result.exit_code == 0
    document = json.loads(result.stdout)
    assert (document["has_changes"], document["complete"]) == (False, True)
    assert document["skill_files"] == {
        "changed": [{
            "asset_type": "prompt", "asset_name": "inspect", "before": [ONE], "after": [TWO],
            "statuses": {"a": ["match"], "b": ["changed"]}, "unknown_checks": {"a": 0, "b": 0},
        }],
        "same": [],
        "not_known": [],
    }
    for schema in SCHEMAS:
        Draft202012Validator(json.loads((ROOT / schema).read_text())).validate(document)

    github = _nova(a, b, "--output-format", "github-annotation").output
    assert "::notice title=NovaFabric Diff::Skill file: prompt:inspect" in github
    assert "::error" not in github


@pytest.mark.parametrize(
    "absent",
    [
        _skill(None, "missing"),
        _skill(None, "unreadable"),
        _skill("sha256:short"),
        {**_asset(), "skill_check": "forged"},
        _asset(),
    ],
    ids=["missing", "unreadable", "bad-digest", "not-an-object", "not-checked"],
)
@pytest.mark.parametrize("other", [_skill(ONE), _skill(None, "missing")], ids=["read", "missing"])
def test_a_file_without_a_digest_is_not_known(
    tmp_path: Path, absent: dict[str, Any], other: dict[str, Any]
) -> None:
    a, b = _capsule(tmp_path, "A", absent), _capsule(tmp_path, "B", other)
    for left, right in ((a, b), (b, a)):
        report = DiffEngine().compare(left, right)
        found = report.skill_files
        assert (found["changed"], found["same"]) == ([], [])
        assert [entry["asset_name"] for entry in found["not_known"]] == ["inspect"]
        assert not report.has_changes and report.is_complete
        for schema in SCHEMAS:
            Draft202012Validator(json.loads((ROOT / schema).read_text())).validate(
                report.as_dict()
            )
    output = _nova(a, b).output
    assert "not known, so not compared: prompt:inspect (" in output
    assert "a skill file differs" not in output


def test_the_same_file_is_only_in_the_json(tmp_path: Path) -> None:
    a = _capsule(tmp_path, "A", _skill(None, "missing"), _skill(ONE))
    b = _capsule(tmp_path, "B", _skill(ONE, "revoked"))
    found = DiffEngine().compare(a, b).skill_files
    assert (found["changed"], found["not_known"]) == ([], [])
    assert found["same"][0]["statuses"] == {"a": ["match", "missing"], "b": ["revoked"]}
    assert found["same"][0]["unknown_checks"] == {"a": 1, "b": 0}
    assert "Skill files" not in _nova(a, b).output


def test_a_file_that_changed_during_one_run_differs(tmp_path: Path) -> None:
    a = _capsule(tmp_path, "A", _skill(ONE), _skill(ONE))
    b = _capsule(tmp_path, "B", _skill(ONE), _skill(TWO, "changed"))
    changed = DiffEngine().compare(a, b).skill_files["changed"]
    assert [(entry["before"], entry["after"]) for entry in changed] == [([ONE], [ONE, TWO])]


def test_an_asset_without_a_file_check_or_in_one_run_only_has_no_entry(tmp_path: Path) -> None:
    a = _capsule(tmp_path, "A", _asset(), _skill(ONE, name="only-a"))
    b = _capsule(tmp_path, "B", _asset(), _skill(TWO, name="only-b"))
    report = DiffEngine().compare(a, b)
    assert report.skill_files == {}
    assert "skill_files" not in report.as_dict()


def test_another_registry_version_is_still_the_counted_change(tmp_path: Path) -> None:
    a = _capsule(tmp_path, "A", _skill(ONE))
    b = _capsule(tmp_path, "B", _skill(TWO, version="2"))
    report = DiffEngine().compare(a, b)
    assert report.changed_count == 1
    assert len(report.skill_files["changed"]) == 1


def test_an_unresolved_version_does_not_hide_the_file(tmp_path: Path) -> None:
    def unresolved(digest: str) -> dict[str, Any]:
        return {
            "requested_ref": "prompt:inspect@production",
            "resolved_version": "unknown",
            "skill_check": {"status": "unknown", "signature": "none", "file_sha256": digest},
        }

    report = DiffEngine().compare(
        _capsule(tmp_path, "A", unresolved(ONE)), _capsule(tmp_path, "B", unresolved(TWO))
    )
    assert report.assets_not_comparable == ["prompt:inspect"]
    assert not report.is_complete
    assert len(report.skill_files["changed"]) == 1


def test_a_recorded_name_or_status_cannot_forge_a_line(tmp_path: Path) -> None:
    forged = "x\n::error::forged"
    a = _capsule(tmp_path, "A", _skill(ONE, forged, name=forged), _skill(None, forged))
    b = _capsule(tmp_path, "B", _skill(TWO, forged, name=forged), _skill(None, forged))
    for fmt in ("text", "github-annotation"):
        lines = _nova(a, b, "--output-format", fmt).output.splitlines()
        assert not any(line.startswith("::error") for line in lines), fmt
