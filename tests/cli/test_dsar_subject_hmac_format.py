"""``subject_hmac`` must be the pseudonym ``nova subject-proof`` prints."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.cli.dsar import dsar_app
from novafabric.cli.redact import _hmac_subject

runner = CliRunner()

DOCS: dict[str, dict[str, Any]] = {
    "assemble": {"records": []},
    "sla": {
        "request_open": "2026-06-01T12:00:00+00:00",
        "fulfilled_at": "2026-06-08T12:00:00+00:00",
    },
}


def _run(tmp_path: Path, command: str, value: object) -> Any:
    document = tmp_path / "doc.json"
    document.write_text(json.dumps({**DOCS[command], "subject_hmac": value}))
    return runner.invoke(dsar_app, [command, str(document), "--json"])


@pytest.mark.parametrize("command", DOCS)
@pytest.mark.parametrize(
    "value",
    [
        "jane.doe@example.org",
        "sha256:jane.doe@example.org",
        "sha256:" + "a" * 63,
        "sha256:" + "A" * 64,
        "sha256:" + "a" * 64 + "\n",
        ["jane.doe@example.org"],
    ],
    ids=["email", "prefixed-email", "short", "uppercase", "trailing-newline", "list"],
)
def test_other_values_exit_2_without_echo(
    tmp_path: Path, command: str, value: object
) -> None:
    res = _run(tmp_path, command, value)

    assert isinstance(res.exception, SystemExit), repr(res.exception)
    assert res.exit_code == 2
    assert res.stdout == ""
    assert "jane.doe" not in res.output


@pytest.mark.parametrize("command", DOCS)
def test_subject_proof_pseudonym_is_accepted(tmp_path: Path, command: str) -> None:
    pseudonym = _hmac_subject(b"pepper", "jane.doe@example.org")

    res = _run(tmp_path, command, pseudonym)

    assert res.exit_code == 0, res.output
    assert json.loads(res.stdout)["subject_hmac"] == pseudonym


def test_sla_without_subject_hmac_is_accepted(tmp_path: Path) -> None:
    res = _run(tmp_path, "sla", None)

    assert res.exit_code == 0, res.output
