"""``nova verify --json`` on an Evidence Bundle reports the bundle as one JSON object.

Before, ``--json`` on a ``.zip`` was a usage error (exit 2) and no unreadable member
could be named in machine-readable form. The exit codes of a bundle verification are
unchanged: 0 verified, 1 refused.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from seal.test_verify_unreadable_members import (
    DAMAGE,
    MEMBERS,
    UNREADABLE,
    _intact,
    _newer_version,
    _patched,
    _verify,
)


def _report(result: Any) -> dict[str, Any]:
    assert "Traceback" not in result.output, result.output
    payload = json.loads(result.stdout)
    assert isinstance(payload, dict)
    return payload


def test_an_intact_bundle_is_reported_as_valid(tmp_path: Path) -> None:
    result = _verify(tmp_path, _intact(tmp_path), "--json")

    assert result.exit_code == 0, result.output
    report = _report(result)
    assert report["kind"] == "evidence_bundle"
    assert report["valid"] is True
    assert report["artifacts_ok"] is True and report["complete"] is True
    assert report["no_extras"] is True
    assert report["modified"] == [] and report["missing"] == []
    assert report["manifest_hash_ok"] is True
    assert report["bundle_id"]


def test_the_text_report_and_the_exit_code_are_unchanged_without_json(tmp_path: Path) -> None:
    result = _verify(tmp_path, _intact(tmp_path))

    assert result.exit_code == 0, result.output
    assert "Evidence Bundle verification PASSED" in result.output


@pytest.mark.parametrize("damage", sorted(UNREADABLE))
@pytest.mark.parametrize("member", [m for m in MEMBERS if m != "manifest.json"])
def test_an_unreadable_member_is_named_in_the_json_report(
    tmp_path: Path, member: str, damage: str
) -> None:
    flags, method = UNREADABLE[damage]

    result = _verify(
        tmp_path, _patched(_intact(tmp_path), member, flags, method), "--json"
    )

    assert result.exit_code == 1, result.output
    report = _report(result)
    assert report["valid"] is False
    assert member in report["modified"], report


@pytest.mark.parametrize("damage", sorted(UNREADABLE))
def test_an_unreadable_manifest_is_refused_in_json_with_a_reason(
    tmp_path: Path, damage: str
) -> None:
    flags, method = UNREADABLE[damage]

    result = _verify(
        tmp_path, _patched(_intact(tmp_path), "manifest.json", flags, method), "--json"
    )

    assert result.exit_code == 1, result.output
    report = _report(result)
    assert report["valid"] is False
    assert "manifest.json" in report["error"], report


def test_a_member_from_a_newer_zip_version_is_named(tmp_path: Path) -> None:
    raw = _newer_version(_intact(tmp_path), "README.md")

    as_json = _verify(tmp_path, raw, "--json")
    as_text = _verify(tmp_path, raw)

    assert as_json.exit_code == 1 and as_text.exit_code == 1
    report = _report(as_json)
    assert report["valid"] is False
    assert report["member"] == "README.md", report
    assert "zip file version" in report["error"]
    assert "README.md" in as_text.output  # the text report names it too


def test_a_member_name_that_is_not_utf8_is_refused_in_json(tmp_path: Path) -> None:
    result = _verify(
        tmp_path, DAMAGE["name-not-utf8"](_intact(tmp_path), "README.md"), "--json"
    )

    assert result.exit_code == 1, result.output
    report = _report(result)
    assert report["valid"] is False
    assert "not valid UTF-8" in report["error"]


def test_a_missing_bundle_is_a_json_error_with_exit_one(tmp_path: Path) -> None:
    from typer.testing import CliRunner

    from novafabric.cli.main import app

    result = CliRunner().invoke(app, ["verify", "--json", str(tmp_path / "none.zip")])

    assert result.exit_code == 1, result.output
    report = _report(result)
    assert report["valid"] is False and "not found" in report["error"]


@pytest.mark.parametrize("option", ["--ca-bundle", "--seal-config"])
def test_options_for_capsule_directories_are_still_refused_with_json_on_a_bundle(
    tmp_path: Path, option: str
) -> None:
    other = tmp_path / "other.pem"
    other.write_text("x")

    result = _verify(tmp_path, _intact(tmp_path), "--json", option, str(other))

    assert result.exit_code == 2, result.output
    assert "is supported for capsule directories" in " ".join(result.output.split())
