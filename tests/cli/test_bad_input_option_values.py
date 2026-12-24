"""A bad option value is one line of error text, not a traceback.

Found by giving every option of every command, one at a time, a value it cannot use while the
other arguments were usable: text that is not UTF-8, text that looks like Rich markup, a date
at the end of the calendar, a number with too many digits, an empty string.
"""

from __future__ import annotations

import shutil
from datetime import datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.assure.baseline import BaselineError, baseline_run_from_capsule
from novafabric.cli.main import app
from novafabric.compliance.incident.models import Incident
from novafabric.query.errors import QueryParseError
from novafabric.query.parser import parse_timestamp

runner = CliRunner()

FIXTURES = Path(__file__).parents[1] / "fixtures"
GOLDEN = next((FIXTURES / "golden-capsule").rglob("capsule.yaml")).parent

#: How Python shows the byte 0xff of an argument that is not UTF-8.
NOT_UTF8 = "\udcff"
MARKUP = "[/bold]"
DATE = "2026-01-02T00:00:00Z"
#: Both are valid dates that UTC cannot hold.
PAST_THE_END = "9999-12-31T23:59:59-14:00"
BEFORE_THE_START = "0001-01-01T00:00:00+14:00"


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("HOME", "XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME"):
        monkeypatch.setenv(name, str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home" / "nf"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "home" / "audit.jsonl"))
    monkeypatch.chdir(tmp_path)
    shutil.copytree(GOLDEN, tmp_path / "cap")


def _refused(args: list[str], *words: str, code: int | None = None) -> str:
    result = runner.invoke(app, args)
    assert result.exception is None or isinstance(result.exception, SystemExit), result.exception
    assert result.exit_code not in (0, None), result.output
    if code is not None:
        assert result.exit_code == code, result.output
    shown = " ".join(result.output.split())
    for word in words:
        assert word in shown
    return shown


@pytest.mark.parametrize(
    "command",
    [
        "assure-baseline pin --capsule cap --id b --criterion goal --pinned-at " + DATE + " --run",
        "assure-run record --ran-at 2026-01-02T00:00:00Z --cadence 1 --schedule",
        "dataset provenance-card --version 1 --source s --hash " + "a" * 64,
        "export-nis2 cap --output out --incident-id",
        "annotate confirm",
        "lineage time-travel --asof x",
        "kg init --path",
        "kg build cap --no-validate --path",
    ],
)
def test_an_argument_that_is_not_utf8_is_one_error_line(command: str) -> None:
    _refused([*command.split(), NOT_UTF8], "error: ", "not UTF-8", code=2)


def test_another_encoding_error_is_not_reported_as_bad_input(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(*_: object, **__: object) -> None:
        "é".encode("ascii")

    monkeypatch.setattr("novafabric.cli.main._get_version", fail)
    result = runner.invoke(app, ["--version"])
    assert isinstance(result.exception, UnicodeEncodeError)


@pytest.mark.parametrize(
    "command",
    [
        "capsule delete --registry r VALUE",
        "capsule delete --registry r 01M8Z7FAMBWQH73PH4WBQJNTJQ --capsule-dir VALUE",
        "euaiact export --from VALUE",
        "euaiact export --to VALUE",
        "eval cost VALUE",
        "forensics timeline VALUE",
        "forensics timeline cap/capsule.yaml --capsule-root VALUE",
        "insurance coverage check --exclusions x --facts x --event-kind x --capsule VALUE",
        "insurance liability show --capsule VALUE",
        "insurance liability show --capsule cap --chain VALUE",
        "insurance sla verify --sla x --observed x --capsule VALUE",
        "kg attack-path cap --from VALUE --to run:x",
        "kg blast-radius cap --entity VALUE",
        "mcp risk-report VALUE",
        "mcp scan VALUE",
        "merkle-tree VALUE",
        "redaction-xray VALUE",
        "toolschema conformance --capsule VALUE",
        "toolschema conformance --capsule cap --verify VALUE",
        "trust-radar VALUE",
        "audit verify VALUE",
        "db migrate-to-postgres --target postgresql://h/d --source VALUE",
        "db upgrade --backend VALUE",
        "db upgrade --track VALUE",
        "retention plan --registry x --action VALUE",
        "retention explain --registry x VALUE",
        "run lineage --edge-types VALUE x",
        "run show VALUE",
        "run validate-distributed VALUE",
        "safety-case build VALUE",
        "safety-case verify x --capsule VALUE",
    ],
)
def test_a_value_that_looks_like_markup_is_shown_as_written(command: str) -> None:
    _refused([MARKUP if a == "VALUE" else a for a in command.split()], MARKUP)


@pytest.mark.parametrize("command", ["ingest-capsule --all --capsule-dir VALUE", "run lineage VALUE"])
def test_a_successful_command_shows_markup_as_written(command: str) -> None:
    result = runner.invoke(app, [MARKUP if a == "VALUE" else a for a in command.split()])
    assert result.exit_code == 0, result.exception
    assert MARKUP in "".join(result.output.split())


def test_alias_names_that_look_like_markup_are_shown_as_written() -> None:
    listed = runner.invoke(app, ["kg", "alias", "list", MARKUP])
    assert listed.exit_code == 0, listed.output
    assert MARKUP in listed.output
    added = runner.invoke(app, ["kg", "alias", "register", MARKUP, "[/x]"])
    assert added.exit_code == 0, added.output
    assert MARKUP in added.output and "[/x]" in added.output


@pytest.mark.parametrize("option", ["--occurred-at", "--aware-at"])
@pytest.mark.parametrize("value", [PAST_THE_END, BEFORE_THE_START])
def test_an_incident_date_utc_cannot_hold_is_refused(option: str, value: str) -> None:
    given = {"--occurred-at": "2026-01-02T00:00:00Z", option: value}
    args = "incident open --title t --classification c --severity high".split()
    _refused([*args, *[x for pair in given.items() for x in pair]], "cannot be converted to UTC")


def test_the_incident_model_refuses_it_as_a_value_error() -> None:
    with pytest.raises(ValueError, match="cannot be converted to UTC"):
        Incident(
            title="t",
            classification="c",
            severity="high",
            occurred_at=datetime.fromisoformat(PAST_THE_END),
        )


@pytest.mark.parametrize("option", ["--since", "--until"])
@pytest.mark.parametrize("value", [PAST_THE_END, BEFORE_THE_START])
def test_a_trend_window_utc_cannot_hold_is_refused(option: str, value: str) -> None:
    _refused(["trend", "--metric", "latency", option, value], option[2:], "timestamp")


def test_the_query_parser_keeps_the_offset_of_a_usable_timestamp() -> None:
    value = "2026-01-02T03:04:05+02:00"
    assert parse_timestamp(value, clause="since").isoformat() == value
    with pytest.raises(QueryParseError, match="invalid since timestamp"):
        parse_timestamp(PAST_THE_END, clause="since")


def test_an_empty_run_id_cannot_be_pinned() -> None:
    with pytest.raises(BaselineError, match="run_id must not be empty"):
        baseline_run_from_capsule("", Path("cap"))
    args = ("assure-baseline pin --capsule cap --id b --criterion goal --pinned-at " + DATE + " --run").split()
    _refused([*args, ""], "Cannot pin baseline: run_id must not be empty", code=2)


def test_an_empty_export_destination_is_refused_before_anything_is_written(tmp_path: Path) -> None:
    before = sorted(tmp_path.iterdir())
    _refused(["export-blob", "--dest", "", "--capsule", "cap"], "--dest", "empty", code=2)
    assert sorted(tmp_path.iterdir()) == before


@pytest.mark.parametrize("value", ["nope", "", MARKUP])
def test_an_unknown_rdf_format_is_a_usage_error(value: str) -> None:
    pytest.importorskip("rdflib")
    (Path("cap") / "lineage.jsonl").touch()
    _refused(
        ["kg", "build-provenance", "cap", "--no-validate", "--format", value], "--format", code=2
    )


@pytest.mark.parametrize("count", [2**63, 10**30])
def test_more_approvals_than_the_store_can_hold_are_refused(count: int) -> None:
    _refused(
        ["label", "protect", "prompt:p", "production", "--required-approvals", str(count)],
        "required_approvals must be at most",
    )


@pytest.mark.parametrize("command", ["issue-token --subject s", "api-key create --owner o"])
@pytest.mark.parametrize("value", ["9" * 5_000, "9" * 5_000 + "d", "0" * 5_000])
def test_an_expiry_with_too_many_digits_is_a_usage_error(command: str, value: str) -> None:
    _refused(["server", *command.split(), "--expires-in", value], "--expires-in", code=2)


def test_leading_zeros_do_not_change_an_expiry() -> None:
    from novafabric.cli.server import _parse_days

    assert _parse_days("0" * 5_000 + "90d") == 90
