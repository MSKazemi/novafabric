"""A failed Postgres connection never prints the DSN or its password.

``PostgresBackend.info`` let psycopg's exception escape unchanged. libpq's DSN-parse
errors quote the offending token, so a URL password with a bare ``%`` came back as
``invalid percent-encoded token: "<password>"``. ``nova doctor --check-storage``
printed that line, and ``nova support-bundle`` stored it in an archive meant to be
shared.
"""

from __future__ import annotations

import sys
from unittest.mock import MagicMock

import pytest
from typer.testing import CliRunner

from novafabric.storage._postgres import PostgresBackend, PostgresUnavailableError

PASSWORD = "pa%zzss"
DSN = f"postgresql://nova:{PASSWORD}@db.example:5432/novadb"


class FakeProgrammingError(Exception):
    """Stands in for ``psycopg.ProgrammingError`` (libpq DSN-parse failures)."""


class FakeOperationalError(Exception):
    """Stands in for ``psycopg.OperationalError`` (connection failures)."""


def _fake_psycopg(monkeypatch: pytest.MonkeyPatch, error: Exception) -> MagicMock:
    fake = MagicMock()
    fake.ProgrammingError = FakeProgrammingError
    fake.OperationalError = FakeOperationalError
    fake.connect.side_effect = error
    monkeypatch.setitem(sys.modules, "psycopg", fake)
    return fake


def test_parse_error_quoting_the_password_is_not_echoed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fake_psycopg(
        monkeypatch, FakeProgrammingError(f'invalid percent-encoded token: "{PASSWORD}"')
    )
    with pytest.raises(PostgresUnavailableError) as info:
        PostgresBackend(DSN).info()
    message = str(info.value)
    assert PASSWORD not in message
    assert "nova:" not in message
    assert "db.example/novadb" in message
    assert "could not be parsed" in message
    # The original exception (and its text) is not chained into a traceback.
    assert info.value.__cause__ is None
    assert info.value.__suppress_context__ is True


def test_connection_error_keeps_its_text_but_not_the_secret(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fake_psycopg(
        monkeypatch,
        FakeOperationalError(
            f'connection to server at "db.example" failed: FATAL: password '
            f'authentication failed (dsn {DSN}, password {PASSWORD})'
        ),
    )
    with pytest.raises(PostgresUnavailableError) as info:
        PostgresBackend(DSN).info()
    message = str(info.value)
    assert PASSWORD not in message
    assert DSN not in message
    assert "password authentication failed" in message
    assert "FakeOperationalError" in message
    assert "***" in message


def test_libpq_text_naming_the_role_is_kept_as_documented(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The docs say the DSN and the password are never printed, and that libpq's own text
    # (which can name the role) is kept. This pins the second half so the docs cannot
    # drift back to claiming the user is hidden.
    _fake_psycopg(
        monkeypatch,
        FakeOperationalError(
            'connection to server at "db.example" (10.0.0.5), port 5432 failed: FATAL:  '
            'password authentication failed for user "nova"'
        ),
    )
    with pytest.raises(PostgresUnavailableError) as info:
        PostgresBackend(DSN).info()
    message = str(info.value)
    assert 'for user "nova"' in message
    assert "10.0.0.5" in message
    assert PASSWORD not in message and DSN not in message


def test_decoded_url_password_is_scrubbed_too(monkeypatch: pytest.MonkeyPatch) -> None:
    dsn = "postgresql://nova:p%40ss%20word@db.example/novadb"
    _fake_psycopg(monkeypatch, FakeOperationalError("server said p@ss word and p%40ss%20word"))
    with pytest.raises(PostgresUnavailableError) as info:
        PostgresBackend(dsn).info()
    message = str(info.value)
    assert "p@ss word" not in message
    assert "p%40ss%20word" not in message


def test_keyword_dsn_password_is_scrubbed(monkeypatch: pytest.MonkeyPatch) -> None:
    dsn = "host=db.example dbname=novadb user=nova password='s3cr3t-value'"
    _fake_psycopg(monkeypatch, FakeOperationalError("rejected s3cr3t-value"))
    with pytest.raises(PostgresUnavailableError) as info:
        PostgresBackend(dsn).info()
    message = str(info.value)
    assert "s3cr3t-value" not in message
    assert "db.example/novadb" in message


def test_unparseable_keyword_dsn_drops_the_error_text(monkeypatch: pytest.MonkeyPatch) -> None:
    # An unquoted password with a space: neither libpq nor redact_dsn can split it,
    # so its tail cannot be located in the message and the text is dropped.
    dsn = "host=db.example dbname=novadb password=se cret"
    _fake_psycopg(monkeypatch, FakeOperationalError('missing "=" after "cret"'))
    with pytest.raises(PostgresUnavailableError) as info:
        PostgresBackend(dsn).info()
    message = str(info.value)
    assert "cret" not in message
    assert "malformed" in message


def test_real_psycopg_parse_error_does_not_leak() -> None:
    pytest.importorskip("psycopg")
    # Port 1 on loopback: if libpq did accept the DSN, the connect fails at once.
    dsn = f"postgresql://nova:{PASSWORD}@127.0.0.1:1/novadb?connect_timeout=2"
    with pytest.raises(PostgresUnavailableError) as info:
        PostgresBackend(dsn).info()
    assert PASSWORD not in str(info.value)
    assert "127.0.0.1/novadb" in str(info.value)


def test_success_path_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    cursor = MagicMock()
    cursor.fetchone.side_effect = [[3], [1], [2], [3], [4]]
    conn = MagicMock()
    conn.__enter__ = MagicMock(return_value=conn)
    conn.__exit__ = MagicMock(return_value=False)
    conn.execute.return_value = cursor
    fake = MagicMock()
    fake.connect.return_value = conn
    monkeypatch.setitem(sys.modules, "psycopg", fake)
    info = PostgresBackend("postgresql://localhost/test").info()
    assert info.schema_version == 3
    assert info.row_counts == {
        "assets": 1,
        "eval_results": 2,
        "lineage_nodes": 3,
        "lineage_edges": 4,
    }


def test_doctor_check_storage_does_not_print_the_password(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from novafabric.cli.main import app

    _fake_psycopg(
        monkeypatch, FakeProgrammingError(f'invalid percent-encoded token: "{PASSWORD}"')
    )
    result = CliRunner().invoke(
        app, ["doctor", "--check-storage", "--backend", "postgres", "--postgres-dsn", DSN]
    )
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit)
    assert PASSWORD not in result.output
    assert "db.example/novadb" in result.output


def test_support_bundle_does_not_store_the_password(monkeypatch: pytest.MonkeyPatch) -> None:
    from novafabric.support_bundle._collect import collect_doctor

    monkeypatch.setenv("NOVAFABRIC_BACKEND", "postgres")
    monkeypatch.setenv("NOVAFABRIC_POSTGRES_DSN", DSN)
    _fake_psycopg(
        monkeypatch, FakeProgrammingError(f'invalid percent-encoded token: "{PASSWORD}"')
    )
    result = collect_doctor()
    assert result["storage"]["ok"] is False
    assert PASSWORD not in str(result)
