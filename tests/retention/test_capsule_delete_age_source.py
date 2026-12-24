"""``nova capsule delete --age-days`` is audited as an asserted age, beside the measured one.

The retention window check uses the smaller of the typed and measured ages. The ``capsule.delete``
audit entry must show what was asserted (``age_days``, ``age_source``) and what the
manifest's ``created_at`` measures (``computed_age_days``), so a reviewer can tell
them apart (owner decision A29).
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.capsule import _computed_age_days
from novafabric.cli.main import app
from novafabric.retention.holds import place_hold

runner = CliRunner()
RUN = "01M5JDD2Y0VKD0XK5YZ4CZNND8"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    monkeypatch.setenv("HOME", str(tmp_path / "user-home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg-data"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    return tmp_path


def _capsule(home: Path, created_at: str | None) -> Path:
    d = home / "home" / "capsules" / RUN
    d.mkdir(parents=True)
    body = f"run_id: {RUN}\n" + (f"created_at: '{created_at}'\n" if created_at else "")
    (d / "capsule.yaml").write_text(body)
    return d


def _delete_entry(home: Path, *extra: str) -> dict[str, object]:
    res = runner.invoke(app, ["capsule", "delete", RUN, "--registry", "default", *extra])
    assert isinstance(res.exception, SystemExit) or res.exception is None, res.exception
    assert res.exit_code == 0, res.output
    entries = [
        json.loads(line)
        for line in (home / "audit.jsonl").read_text().splitlines()
        if line.strip()
    ]
    [entry] = [e for e in entries if e["event_type"] == "capsule.delete"]
    details: dict[str, object] = entry["details"]
    return details


def test_a_typed_age_is_recorded_as_user_beside_the_computed_age(home: Path) -> None:
    created = (datetime.now(timezone.utc) - timedelta(days=10, hours=1)).isoformat()
    cap = _capsule(home, created)
    details = _delete_entry(home, "--age-days", "1826")
    assert details["age_days"] == 1826
    assert details["age_source"] == "user"
    assert details["computed_age_days"] == 10
    assert not cap.exists()


def test_an_explicit_zero_is_still_user_asserted(home: Path) -> None:
    _capsule(home, (datetime.now(timezone.utc) - timedelta(days=3, hours=1)).isoformat())
    details = _delete_entry(home, "--age-days", "0")
    assert (details["age_days"], details["age_source"]) == (0, "user")
    assert details["computed_age_days"] == 3


def test_an_omitted_age_is_recorded_as_the_default(home: Path) -> None:
    _capsule(home, (datetime.now(timezone.utc) - timedelta(days=5, hours=1)).isoformat())
    details = _delete_entry(home)
    assert (details["age_days"], details["age_source"]) == (0, "default")
    assert details["computed_age_days"] == 5


def test_an_undated_manifest_has_no_computed_age(home: Path) -> None:
    _capsule(home, None)
    details = _delete_entry(home, "--age-days", "400")
    assert (details["age_days"], details["age_source"]) == (400, "user")
    assert details["computed_age_days"] is None


def test_a_typed_age_can_tighten_the_retention_check(home: Path) -> None:
    """A too-young typed age is refused even if the capsule is old."""
    cap = _capsule(home, (datetime.now(timezone.utc) - timedelta(days=4000)).isoformat())
    policy = home / "home" / "registries" / "default" / "retention-policy.yaml"
    policy.parent.mkdir(parents=True)
    policy.write_text(
        "registry: default\nretention_days: 3650\ndeletion_mode: defensible\nlegal_hold_ids: []\n"
    )
    res = runner.invoke(
        app, ["capsule", "delete", RUN, "--registry", "default", "--age-days", "1"]
    )
    assert res.exit_code == 1, res.output
    assert cap.is_dir()


@pytest.mark.parametrize("age", [10, None], ids=["young", "undated"])
def test_a_typed_age_cannot_bypass_the_retention_window(home: Path, age: int | None) -> None:
    created = (
        None
        if age is None
        else (datetime.now(timezone.utc) - timedelta(days=age, hours=1)).isoformat()
    )
    cap = _capsule(home, created)
    policy = home / "home" / "registries" / "default" / "retention-policy.yaml"
    policy.parent.mkdir(parents=True)
    policy.write_text("registry: default\nretention_days: 30\n")
    args = ["capsule", "delete", RUN, "--registry", "default", "--age-days", "1826"]
    res = runner.invoke(app, args)
    assert res.exit_code == 1, res.output
    assert "retention window" in res.output
    assert cap.is_dir()


@pytest.mark.parametrize(
    "created_at",
    ["not a date", None],
    ids=["unparsable", "absent"],
)
def test_computed_age_is_none_when_not_measurable(
    tmp_path: Path, created_at: str | None
) -> None:
    d = tmp_path / RUN
    d.mkdir()
    body = f"run_id: {RUN}\n" + (f"created_at: '{created_at}'\n" if created_at else "")
    (d / "capsule.yaml").write_text(body)
    assert _computed_age_days(d) is None


def test_computed_age_is_none_for_a_future_date_or_a_missing_manifest(tmp_path: Path) -> None:
    d = tmp_path / RUN
    d.mkdir()
    assert _computed_age_days(d) is None
    future = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()
    (d / "capsule.yaml").write_text(f"run_id: {RUN}\ncreated_at: '{future}'\n")
    assert _computed_age_days(d) is None


def test_computed_age_is_none_for_a_linked_manifest(tmp_path: Path) -> None:
    target = tmp_path / "elsewhere.yaml"
    target.write_text(f"run_id: {RUN}\ncreated_at: '2020-01-01T00:00:00+00:00'\n")
    d = tmp_path / RUN
    d.mkdir()
    (d / "capsule.yaml").symlink_to(target)
    assert _computed_age_days(d) is None


def test_a_retention_refusal_explains_the_age_and_prefixes_once(home: Path) -> None:
    cap = _capsule(home, (datetime.now(timezone.utc) - timedelta(days=4000)).isoformat())
    policy = home / "home" / "registries" / "default" / "retention-policy.yaml"
    policy.parent.mkdir(parents=True)
    policy.write_text("registry: default\nretention_days: 3650\n")
    res = runner.invoke(app, ["capsule", "delete", RUN, "--registry", "default"])
    assert res.exit_code == 1, res.output
    out = " ".join(res.output.split())
    assert out.count("Deletion blocked:") == 1
    assert "0 days elapsed" in out
    assert "smaller of --age-days (not given = 0) and the manifest age" in out
    assert cap.is_dir()


@pytest.mark.parametrize(
    ("typed", "age", "source"), [([], 0, "default"), (["--age-days", "5000"], 5000, "user")]
)
def test_a_retention_refusal_is_audited(
    home: Path, typed: list[str], age: int, source: str
) -> None:
    """Like a refusal by a hold: who asks to delete too early is on record."""
    _capsule(home, (datetime.now(timezone.utc) - timedelta(days=10, hours=1)).isoformat())
    policy = home / "home" / "registries" / "default" / "retention-policy.yaml"
    policy.parent.mkdir(parents=True)
    policy.write_text("registry: default\nretention_days: 3650\n")
    res = runner.invoke(app, ["capsule", "delete", RUN, "--registry", "other", *typed])
    assert res.exit_code == 1, res.output
    [entry] = [json.loads(line) for line in (home / "audit.jsonl").read_text().splitlines()]
    assert (entry["event_type"], entry["resource_id"]) == ("run.index_delete_refused", RUN)
    assert entry["details"] == {
        "code": "retention_window_active",
        "registry": "other",
        "via": "nova capsule delete",
        "age_days": age,
        "age_source": source,
        "computed_age_days": 10,
    }


def test_a_policy_that_cannot_be_read_is_still_audited_once(home: Path) -> None:
    _capsule(home, None)
    policy = home / "home" / "registries" / "default" / "retention-policy.yaml"
    policy.parent.mkdir(parents=True)
    policy.write_text("{broken\n")
    res = runner.invoke(app, ["capsule", "delete", RUN, "--registry", "default"])
    assert res.exit_code == 1, res.output
    [entry] = [json.loads(line) for line in (home / "audit.jsonl").read_text().splitlines()]
    assert entry["details"]["code"] == "retention_policy_unavailable"


def test_age_days_help_names_the_audit_fields() -> None:
    res = runner.invoke(app, ["capsule", "delete", "--help"])
    assert res.exit_code == 0
    assert "age_source" in " ".join(res.output.split())


def test_a_hold_refusal_prefixes_once(home: Path) -> None:
    cap = _capsule(home, None)
    place_hold("default", "litigation", actor="legal")
    res = runner.invoke(app, ["capsule", "delete", RUN, "--registry", "default"])
    assert res.exit_code == 1, res.output
    assert res.output.count("Deletion blocked") == 1
    assert "legal hold" in res.output
    assert cap.is_dir()
