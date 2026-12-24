"""What decides fails, and what only reports says so, while the NovaSeal config is unusable.

A removed seal cannot then be told from one that was never made. A command whose exit code
is a verdict, a replay that serves the recorded responses and a new score take neither
capsule, as with a config that loads they do not take the one whose seal was removed. A
report is still written, and stderr says that a removed seal was not looked for.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from novafabric.eval.score_store import ScoreSealBrokenError, score_target, seal_findings
from novafabric.replay import ReplayEngine, ReplayFlags
from novafabric.replay._capsule_seal import read_capsule_seal
from novafabric.trust.novaseal.removed_seal import CONFIG_NOT_USABLE

from .test_unusable_seal_config import (  # noqa: F401 — host is a fixture
    Host,
    _misspell,
    _never_sealed,
    _nova,
    host,
)

VERDICTS = pytest.mark.parametrize(
    ("command", "code"),
    [
        ("energy verify {cap}", 3),
        ("eval contamination-check {cap}", 4),
        ("provenance verify --capsule {cap} --strict", 1),
    ],
)
REPORTS = [
    "energy report {cap}",
    "cost estimate {cap}",
    "lineage import {cap}",
    "provenance verify --capsule {cap}",
    "comment list --subject {cap}",
    "evidence completeness {cap}",
    "diff {cap} {cap}",
    "audit map --data-dir {root}",
    "euaiact export --capsules-dir {runs} -o {root}/eu.json",
    "export-nis2 {cap} --incident-id i1 -o {root}/nis2.json",
]


@pytest.fixture
def never(host: Host) -> Path:  # noqa: F811
    """A capsule that was never sealed, alone in its ``capsules/``."""
    capsule = _never_sealed(host)
    alone = host.home.parent / "alone" / "capsules" / "never"
    shutil.copytree(capsule, alone)
    (alone / "energy-receipts.jsonl").write_text("")
    return alone


def _run(command: str, capsule: Path):  # type: ignore[no-untyped-def]
    names = {"cap": capsule, "runs": capsule.parent, "root": capsule.parent.parent}
    return _nova(*(part.format(**names) for part in command.split()))


def _code(command: str) -> int:
    """``audit map`` exits 1 here: a required control has no evidence."""
    return 1 if command.startswith("audit map") else 0


def _said(text: str) -> str:
    return " ".join(text.split())


@VERDICTS
def test_a_verdict_does_not_pass_a_capsule_without_a_seal(
    host: Host, never: Path, command: str, code: int  # noqa: F811
) -> None:
    assert _run(command, never).exit_code == 0
    assert _run(command, host.stripped).exit_code == code
    _misspell(host)
    for capsule in (never, host.stripped):
        result = _run(command, capsule)
        assert result.exit_code == code, result.output
        said = _said(result.stderr)
        assert said.count("Finding: ") == 1
        assert f"{capsule.name} has no seal, and it could not be checked whether" in said
        assert "merkel_db" in said
        assert "may have been changed" not in result.output


@VERDICTS
def test_an_intact_seal_is_said_to_be_unchecked(
    host: Host, command: str, code: int  # noqa: F811
) -> None:
    _misspell(host)
    result = _run(command, host.signed)
    assert result.exit_code == code, result.output
    assert "the seal of signed could not be checked" in _said(result.stderr)


@pytest.mark.parametrize("command", REPORTS)
def test_a_report_says_that_a_removed_seal_was_not_looked_for(
    host: Host, never: Path, command: str  # noqa: F811
) -> None:
    before = _run(command, never)
    assert before.exit_code == _code(command), before.output
    assert "removed" not in before.stderr
    _misspell(host)
    result = _run(command, never)
    assert result.exit_code == before.exit_code, result.output
    assert _said(result.stderr).count(CONFIG_NOT_USABLE) == 1
    assert "Finding: " not in result.stderr
    assert CONFIG_NOT_USABLE not in _said(result.stdout)


@pytest.mark.parametrize("command", ["lineage import {runs}", "audit map --data-dir {root}"])
def test_many_capsules_give_one_line(
    host: Host, never: Path, command: str  # noqa: F811
) -> None:
    for name in ("second", "third"):
        shutil.copytree(never, never.with_name(name))
    _misspell(host)
    result = _run(command, never)
    assert result.exit_code == _code(command), result.output
    assert _said(result.stderr).count(CONFIG_NOT_USABLE) == 1


@pytest.mark.parametrize("mode", ["mocked", "intervention"])
def test_a_replay_that_serves_refuses(
    host: Host, never: Path, tmp_path: Path, mode: str  # noqa: F811
) -> None:
    def error(capsule: Path) -> str:
        flags = ReplayFlags(mode=mode, dry_run=True)
        result = ReplayEngine(capsule, flags, base_dir=tmp_path / "replays").run()
        return str((result.error or {}).get("message", ""))

    assert "seal" not in error(never)
    assert "seal_removed" in error(host.stripped)
    _misspell(host)
    for capsule in (never, host.stripped):
        assert "seal_config_unusable" in error(capsule)
        assert "does not verify" not in error(capsule)
        assert str(host.config) not in error(capsule)
    # What only shows the capsule still calls it unsealed.
    assert read_capsule_seal(never).state == "unsealed"


def test_a_replay_that_serves_nothing_goes_on(
    host: Host, never: Path, tmp_path: Path  # noqa: F811
) -> None:
    _misspell(host)
    flags = ReplayFlags(mode="forensic")
    result = ReplayEngine(never, flags, base_dir=tmp_path / "replays").run()
    assert result.capsule_seal == {"state": "unsealed"}
    assert result.status != "aborted", result.error


def test_the_forecasts_of_a_replay_agree_with_it(host: Host, never: Path) -> None:  # noqa: F811
    pytest.importorskip("fastapi")
    from novafabric.mcp.evidence_tools import EvidenceScope
    from novafabric.serve.routers.replay_workspace import replayability_view

    def forecast() -> tuple[object, object]:
        support = EvidenceScope.from_paths([never.parent]).replay_support("never")
        assert support["seal"] == {"state": "unsealed"}
        codes = {b["code"] for b in support["modes"]["mocked"].get("blockers", [])}
        page = replayability_view("never", never)["current"]
        return "capsule_seal_invalid" in codes, "seal" in str(page.get("refusal"))

    assert forecast() == (False, False)
    _misspell(host)
    assert forecast() == (True, True)


def test_no_score_is_added(host: Host, never: Path) -> None:  # noqa: F811
    assert score_target(never).capsule_log == never / "scores.jsonl"
    _misspell(host)
    for capsule in (never, host.stripped, host.signed):
        with pytest.raises(ScoreSealBrokenError, match="could not be checked") as caught:
            score_target(capsule)
        assert "seal_config_unusable" in str(caught.value)
        assert str(host.config) not in str(caught.value)
    # A list of scores does not call a seal that was never made broken.
    assert seal_findings(never) == []
