"""Square brackets in user input are text, not rich markup.

``x[/b]`` is a closing tag with nothing open, so printing it unescaped raised
``rich.errors.MarkupError`` and the command ended in a traceback.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.cli.drift import app as drift_app
from novafabric.cli.dsar import dsar_app

runner = CliRunner()

TAG = "x[/b]"
HMAC = "sha256:" + "0" * 64
SAMPLES = {"baseline": [1.0, 2.0], "window": [1.0, 2.0], "threshold": 0.2}


def _run(app: Any, args: list[str], exit_code: int) -> None:
    res = runner.invoke(app, args, env={"COLUMNS": "400"})
    assert res.exception is None or isinstance(res.exception, SystemExit), repr(res.exception)
    assert res.exit_code == exit_code, res.output
    assert TAG in res.output


@pytest.mark.parametrize(
    ("app", "command", "document", "exit_code"),
    [
        (drift_app, "detect", {"kind": TAG}, 2),
        (drift_app, "detect", {"metric": "m", **SAMPLES, "threshold": TAG}, 2),
        (drift_app, "detect", {"metric": TAG, **SAMPLES}, 0),
        (drift_app, "silent-failure", {"runs": [], "threshold": TAG}, 2),
        (
            drift_app,
            "silent-failure",
            {"runs": [{"run_id": TAG, "status": "success", "quality_signal": 0}], "threshold": 1},
            0,
        ),
        (
            drift_app,
            "root-cause",
            {"baseline": [], "drifted": [{"kind": "model", "ref": TAG}]},
            0,
        ),
        (drift_app, "fingerprint", {"run": {"run_id": TAG, "calls": [{"name": TAG, "arguments": {}}]}}, 0),
        (drift_app, "fingerprint", {"run": {"calls": [], "scores": [TAG]}}, 2),
        (
            dsar_app,
            "assemble",
            {"subject_hmac": HMAC, "records": [{"capsule_id": TAG, "categories": [TAG]}]},
            0,
        ),
        (dsar_app, "assemble", {"subject_hmac": HMAC, "gaps": [TAG]}, 0),
        (dsar_app, "sla", {"request_open": TAG, "fulfilled_at": TAG}, 2),
    ],
)
def test_markup_in_a_document(
    tmp_path: Path, app: Any, command: str, document: dict[str, Any], exit_code: int
) -> None:
    path = tmp_path / "doc.json"
    path.write_text(json.dumps(document))
    _run(app, [command, str(path)], exit_code)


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
def test_markup_in_a_missing_document_path(tmp_path: Path, app: Any, command: str) -> None:
    _run(app, [command, str(tmp_path / TAG)], 2)


@pytest.mark.parametrize(
    "options",
    [
        ["--emit", TAG],
        ["--capsules", TAG],
        ["--emit", "fingerprint", "--run", TAG],
        ["--window", TAG + "..", "--emit", "runs"],
    ],
    ids=["emit", "capsules", "run", "window"],
)
def test_markup_in_collect_options(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, options: list[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    _run(drift_app, ["collect", *options], 2)


def test_markup_in_collect_success_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / TAG).mkdir(parents=True)
    monkeypatch.chdir(tmp_path)
    _run(drift_app, ["collect", "--capsules", TAG], 0)
