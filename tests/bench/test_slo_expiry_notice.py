"""The notice comes before the date on which the SLO catalog guard fails."""

from __future__ import annotations

import datetime as dt
import importlib.util
from pathlib import Path
from types import ModuleType

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts" / "slo_expiry_notice.py"
LAST = dt.date(2027, 2, 1)

CATALOG = """
[[entry]]
id = "b.measured"
status = "measured"
revalidate_by = 2027-02-01

[[entry]]
id = "a.measured-later"
status = "measured"
revalidate_by = 2027-06-01

[[entry]]
id = "c.target"
status = "target"
"""


def _script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("slo_expiry_notice", SCRIPT)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def catalog(tmp_path: Path) -> Path:
    path = tmp_path / "slo_catalog.toml"
    path.write_text(CATALOG)
    return path


@pytest.mark.parametrize(
    ("days_before", "said"), [(31, False), (30, True), (0, True), (-1, True)]
)
def test_an_entry_is_named_from_thirty_days_before_its_last_day(
    catalog: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    days_before: int,
    said: bool,
) -> None:
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    assert _script().main(LAST - dt.timedelta(days=days_before), catalog) == 0
    out = capsys.readouterr().out
    assert ("b.measured" in out) is said
    assert ("expired" in out) is (days_before < 0)
    assert "a.measured-later" not in out
    assert "c.target" not in out


def test_in_actions_it_annotates_and_adds_to_the_job_summary(
    catalog: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    summary = tmp_path / "summary.md"
    summary.write_text("earlier step\n")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    assert _script().main(LAST - dt.timedelta(days=10), catalog) == 0
    assert "::warning title=SLO entry to renew::b.measured: valid until 2027-02-01" in (
        capsys.readouterr().out
    )
    text = summary.read_text()
    assert text.startswith("earlier step\n")
    assert "| `b.measured` | 2027-02-01 | 10 |" in text


def test_the_real_catalog_is_read_and_ci_runs_the_notice(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    # Far enough ahead that every measured entry is due, whatever its date.
    assert _script().main(dt.date(2100, 1, 1)) == 0
    out = capsys.readouterr().out
    from bench.slo import load_catalog

    for eid, entry in load_catalog().items():
        assert (f"{eid}: " in out) is (entry["status"] == "measured"), eid

    workflow = yaml.safe_load((REPO / ".github" / "workflows" / "ci.yml").read_text())
    runs = [step.get("run", "") for step in workflow["jobs"]["lint"]["steps"]]
    assert any("scripts/slo_expiry_notice.py" in run for run in runs)
