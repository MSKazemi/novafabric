"""``nova collector rebuild`` checks its stream, subject and paths before the broker."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.evidence_fabric.rebuild import OffsetReplayRebuilder, RebuildInputError

nats = pytest.importorskip("nats")


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "nf"))
    for name in ("NOVA_NATS_STREAM", "NOVA_NATS_SUBJECT", "NOVA_NATS_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)


@pytest.fixture
def connect(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    """A broker whose stream holds one event."""
    message = MagicMock(data=b'{"run_id": "r1", "seq": 1}', ack=AsyncMock())
    subscription = MagicMock(
        fetch=AsyncMock(side_effect=[[message], TimeoutError()]), unsubscribe=AsyncMock()
    )
    js = MagicMock(pull_subscribe=AsyncMock(return_value=subscription))
    connection = MagicMock(jetstream=MagicMock(return_value=js), close=AsyncMock())
    mock = AsyncMock(return_value=connection)
    mock.js, mock.subscription = js, subscription
    monkeypatch.setattr(nats, "connect", mock)
    return mock


def _run(*args: str) -> tuple[int, str]:
    result = CliRunner().invoke(app, ["collector", "rebuild", "--target", "out", *args])
    assert result.exception is None or isinstance(result.exception, SystemExit), result.output
    return result.exit_code, " ".join(result.output.split())


BAD = [
    ("--stream", "NOVA_NATS_STREAM", "a b"),
    ("--stream", "NOVA_NATS_STREAM", "a.b"),
    ("--stream", "NOVA_NATS_STREAM", "a/b"),
    ("--subject", "NOVA_NATS_SUBJECT", "a b"),
    ("--subject", "NOVA_NATS_SUBJECT", "a..b"),
    ("--subject", "NOVA_NATS_SUBJECT", ".."),
    ("--subject", "NOVA_NATS_SUBJECT", "a.>.b"),
]


@pytest.mark.parametrize(("option", "variable", "value"), BAD)
def test_a_name_nats_refuses_never_reaches_the_broker(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    connect: AsyncMock,
    option: str,
    variable: str,
    value: str,
) -> None:
    code, output = _run(option, value)
    assert code == 2
    assert f"error: {option[2:]} '{value}'" in output
    monkeypatch.setenv(variable, value)
    code, output = _run()
    assert code == 2
    assert f"error: {variable} '{value}'" in output
    connect.assert_not_called()
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("option", ["--stream", "--subject", "--target"])
def test_an_empty_option_is_not_the_default(connect: AsyncMock, option: str) -> None:
    code, output = _run(option, "")
    assert code == 2
    assert "empty" in output
    connect.assert_not_called()


@pytest.mark.parametrize("subject", ["nova.evidence.>", ">", "a.*.c", "a.b*", "$JS.x"])
def test_a_subject_nats_accepts_is_accepted(subject: str) -> None:
    assert OffsetReplayRebuilder(subject=subject)._subject == subject


def test_a_blank_variable_is_the_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVA_NATS_STREAM", " ")
    assert OffsetReplayRebuilder()._stream == "NOVA_EVIDENCE"
    with pytest.raises(RebuildInputError):
        OffsetReplayRebuilder(stream="")


def test_a_rebuild_writes_the_run_and_a_report_in_the_new_target(
    tmp_path: Path, connect: AsyncMock
) -> None:
    code, output = _run("--report", "out/report.json")
    assert code == 0, output
    assert (tmp_path / "out" / "r1.jsonl").exists()
    assert (tmp_path / "out" / "report.json").exists()


def test_no_matching_event_is_said(connect: AsyncMock) -> None:
    connect.subscription.fetch.side_effect = TimeoutError()
    code, output = _run("--subject", "other.>")
    assert code == 0
    assert "no event in stream NOVA_EVIDENCE matches subject other.>" in output


def test_a_subject_the_broker_refuses_is_one_line(tmp_path: Path, connect: AsyncMock) -> None:
    connect.js.pull_subscribe.side_effect = nats.js.errors.BadRequestError(
        code=400, description="consumer filter subject is not valid"
    )
    code, output = _run("--subject", "other.>")
    assert code == 1
    assert "the replay of subject 'other.>' on stream 'NOVA_EVIDENCE' could not start" in output
    assert not (tmp_path / "out").exists()


def test_an_unwritable_target_or_report_is_refused_first(
    tmp_path: Path, connect: AsyncMock
) -> None:
    code, output = _run("--report", "missing/report.json")
    assert code == 2
    assert "--report cannot be written" in output
    (tmp_path / "out").write_text("a file")
    code, output = _run()
    assert code == 2
    assert "--target cannot be written" in output
    connect.assert_not_called()
