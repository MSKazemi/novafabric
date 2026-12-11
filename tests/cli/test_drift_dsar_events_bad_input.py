"""Unreadable or oddly shaped input gives a message, never a traceback."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.drift import app as drift_app
from novafabric.cli.dsar import dsar_app
from novafabric.cli.events import events_app

runner = CliRunner()

BAD_DOCS = {
    "not-utf8": b"\xff",
    "too-deep": b"[" * 100_000,
}


@pytest.mark.parametrize("content", BAD_DOCS.values(), ids=BAD_DOCS.keys())
@pytest.mark.parametrize(
    ("app", "command"),
    [
        (drift_app, "detect"),
        (drift_app, "silent-failure"),
        (drift_app, "root-cause"),
        (drift_app, "fingerprint"),
        (dsar_app, "assemble"),
        (dsar_app, "sla"),
    ],
)
def test_unreadable_document_exits_2(
    tmp_path: Path, app: object, command: str, content: bytes
) -> None:
    document = tmp_path / "doc.json"
    document.write_bytes(content)

    res = runner.invoke(app, [command, str(document)])  # type: ignore[arg-type]

    assert isinstance(res.exception, SystemExit), repr(res.exception)
    assert res.exit_code == 2


GOOD = b'{"type": "capsule.created", "occurred_at": "2026-07-15T00:00:00Z"}'


@pytest.mark.parametrize(
    "bad",
    [b"\xff", b"[" * 100_000, b"42", b"[1]", b'"text"', b"null"],
    ids=["not-utf8", "too-deep", "number", "array", "string", "null"],
)
@pytest.mark.parametrize("extra", [[], ["--type", "capsule.created"], ["--json"]])
def test_tail_skips_bad_line_with_warning(
    tmp_path: Path, bad: bytes, extra: list[str]
) -> None:
    log = tmp_path / "events.jsonl"
    log.write_bytes(bad + b"\n" + GOOD + b"\n")

    res = runner.invoke(events_app, ["tail", "--log", str(log), *extra])

    assert res.exception is None, repr(res.exception)
    assert res.exit_code == 0
    assert "skipping malformed line 1" in res.output
    assert "capsule.created" in res.output


@pytest.mark.parametrize(
    "record",
    [
        b'{"type": "x", "subject": "not-an-object"}',
        b'{"type": null, "occurred_at": null}',
        b'{"type": ["a"], "occurred_at": {}}',
        b'{"type": "\\ud800"}',
    ],
    ids=["subject-string", "nulls", "containers", "lone-surrogate"],
)
def test_tail_prints_oddly_typed_fields(tmp_path: Path, record: bytes) -> None:
    log = tmp_path / "events.jsonl"
    log.write_bytes(record + b"\n")

    res = runner.invoke(events_app, ["tail", "--log", str(log)])

    assert res.exception is None, repr(res.exception)
    assert res.exit_code == 0


def test_tail_since_reads_a_timestamp_without_zone_as_utc(tmp_path: Path) -> None:
    log = tmp_path / "events.jsonl"
    log.write_bytes(b'{"type": "a", "occurred_at": "2026-07-15T00:00:00"}\n')

    res = runner.invoke(
        events_app, ["tail", "--log", str(log), "--since", "2026-07-14T00:00:00Z"]
    )

    assert res.exception is None, repr(res.exception)
    assert "2026-07-15T00:00:00" in res.output


def test_tail_unreadable_log_exits_1(tmp_path: Path) -> None:
    res = runner.invoke(events_app, ["tail", "--log", str(tmp_path)])

    assert isinstance(res.exception, SystemExit), repr(res.exception)
    assert res.exit_code == 1


@pytest.mark.parametrize(
    ("command", "body"),
    [
        ("fingerprint", '{"run": {}, "commutable": 1}'),
        ("fingerprint", '{"run": {}, "idempotent": 1}'),
        ("silent-failure", '{"runs": [1], "threshold": 0.5}'),
        ("root-cause", '{"baseline": [1], "drifted": [2]}'),
    ],
)
def test_wrongly_shaped_drift_document_exits_2(
    tmp_path: Path, command: str, body: str
) -> None:
    document = tmp_path / "doc.json"
    document.write_text(body)

    res = runner.invoke(drift_app, [command, str(document)])

    assert isinstance(res.exception, SystemExit), repr(res.exception)
    assert res.exit_code == 2
