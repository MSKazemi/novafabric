"""Every path option of the server, setup and maintenance commands, with input it cannot use.

Missing, empty, damaged, non-UTF-8 and wrong-kind paths. Each command must end with a
status of its own, never an unhandled exception. Commands that stay running (``serve``,
``server start``, ``lineage consume``, the proxies) have their own tests.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()

_PATH = "{path}"
_NATS = ["--nats-url", "nats://127.0.0.1:1"]
_EXPERIMENT = ["experiment", "run", "--dataset", "{dataset}", "--target", "a@1"]
_EXPORT = ["server", "usage", "export", "--from", "2026-01-01", "--to", "2026-02-01"]

_COMMANDS = [
    ["server", "issue-token", "--subject", "a", "--key-path", _PATH],
    ["server", "revoke-token", "tok", "--key-path", _PATH],
    ["server", "assign-role", "u", "reader", "--db-path", _PATH],
    ["server", "assign-role", "u", "reader", "--config", _PATH],
    ["server", "revoke-role", "u", "reader", "--db-path", _PATH],
    ["server", "list-scim-events", "--db-path", _PATH],
    ["server", "list-scim-events", "--config", _PATH],
    ["server", "scim-map-group", "g", "reader", "--config", _PATH],
    ["server", "scim-map-group", "--list", "--config", _PATH],
    ["server", "saml-metadata", "--config", _PATH],
    ["server", "api-key", "create", "--owner", "a", "--db-path", _PATH],
    ["server", "api-key", "create", "--owner", "a", "--config", _PATH],
    ["server", "api-key", "list", "--db-path", _PATH],
    ["server", "api-key", "revoke", "k", "--db-path", _PATH],
    ["server", "api-key", "rotate", "k", "--db-path", _PATH],
    ["server", "usage", "reconcile", "--capsule-dir", _PATH],
    ["server", "usage", "reconcile", "--config", _PATH],
    ["server", "usage", "reconcile", "--db-path", _PATH],
    [*_EXPORT, "--output", _PATH],
    [*_EXPORT, "--db-path", _PATH],
    ["capture", "--no-daemon", "--masking-config", _PATH, "--", "true"],
    ["capture", "--no-daemon", "--output-dir", _PATH, "--", "true"],
    ["events", "tail", "--log", _PATH],
    ["experiment", "run", "--dataset", _PATH, "--target", "a@1", "--", "true"],
    [*_EXPERIMENT, "--baseline", _PATH, "--", "true"],
    [*_EXPERIMENT, "--score-config", _PATH, "--", "true"],
    [*_EXPERIMENT, "--runs-dir", _PATH, "--", "true"],
    [*_EXPERIMENT, "--experiments-dir", _PATH, "--", "true"],
    [*_EXPERIMENT, "--out", _PATH, "--", "true"],
    ["init", "--home", _PATH],
    ["doctor", "--check-storage", "--db-path", _PATH],
    ["doctor", "--check-tokens", "--db-path", _PATH],
    ["doctor", "--check-server", "--server-config", _PATH],
    ["doctor", "--check-cves", "--advisory-snapshot", _PATH],
    ["doctor", "--recover", "--capsules", _PATH],
    ["support-bundle", "--output", _PATH],
    ["collector", "rebuild", "--target", _PATH, *_NATS],
    ["collector", "rebuild", "--target", "out", "--report", _PATH, *_NATS],
    ["migrate-to-postgres", "--source", _PATH, "--dry-run"],
    ["migrate-to-postgres", "--source", "{database}", "--dry-run", "--log", _PATH],
]

_CONTENT = {
    "empty": b"",
    "damaged": bytes(range(256)) * 16,
    "not-utf8": b"caf\xe9: \xff\n",
    "wrong-shape": b"[1, 2]\n",
}


def _bad_path(root: Path, kind: str) -> str:
    target = root / "input"
    if kind == "missing":
        return str(root / "nope" / "x")
    if kind == "directory":
        target.mkdir()
        return str(target)
    if kind == "empty-argument":
        return ""
    target.write_bytes(_CONTENT[kind])
    return str(target)


@pytest.mark.parametrize(
    "kind", ["missing", "directory", "empty-argument", *_CONTENT]
)
@pytest.mark.parametrize(
    "command", _COMMANDS, ids=[" ".join(c[:-1])[:60] for c in _COMMANDS]
)
def test_input_a_command_cannot_use_ends_with_a_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: list[str], kind: str
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home" / "nf"))
    for name in ("NOVAFABRIC_DB_PATH", "NOVAFABRIC_CAPSULE_DIR", "NOVAFABRIC_BACKEND",
                 "NOVAFABRIC_EXPERIMENTS_DIR", "NOVAFABRIC_POSTGRES_DSN", "NOVA_EVENTS_LOG"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "items.jsonl").write_text('{"id": "1", "input": "x"}\n')
    sqlite3.connect(tmp_path / "ok.db").close()
    values = {
        _PATH: _bad_path(tmp_path, kind),
        "{dataset}": str(tmp_path / "items.jsonl"),
        "{database}": str(tmp_path / "ok.db"),
    }

    result = runner.invoke(app, [values.get(arg, arg) for arg in command])

    assert result.exception is None or isinstance(result.exception, SystemExit), repr(
        result.exception
    )
    assert result.exit_code in (0, 1, 2), result.output
