"""A database password never reaches argv or the console (review storage-backup-09/-10).

``pg_dump``/``pg_restore`` received the full DSN as ``--dbname``, and process argv is
world-readable (``/proc/<pid>/cmdline``, ``ps -ef``) for the whole dump or restore.
``nova db migrate-to-postgres`` printed a keyword DSN's ``password=`` unchanged and cut a
URL password at its first ``@``, leaking the tail. Four redactors had drifted apart;
:mod:`novafabric._dsn` is now the one place.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from novafabric._dsn import libpq_args, redact_dsn

SECRET = "hun@ter2"


@pytest.mark.parametrize("dsn", [
    f"postgresql://nova:{SECRET.replace('@', '%40')}@db.internal:5432/nova",
    f"postgresql://nova:{SECRET}@db.internal:5432/nova",  # an unescaped @ in the password
    f"host=db.internal user=nova password={SECRET} dbname=nova",
    f"host=db.internal user=nova password='{SECRET} x' dbname=nova",
    f"postgresql://nova@db.internal/nova?password={SECRET.replace('@', '%40')}&sslmode=require",
])
def test_redaction_never_shows_the_password(dsn: str) -> None:
    shown = redact_dsn(dsn)
    assert "hun" not in shown and "ter2" not in shown
    assert shown == "db.internal/nova"


@pytest.mark.parametrize(("dsn", "password"), [
    ("postgresql://nova:hun%40ter2@db.internal:5432/nova", SECRET),
    ("postgresql://nova:hun@ter2@db.internal:5432/nova", SECRET),
    (f"host=db.internal user=nova password={SECRET} dbname=nova", SECRET),
    ("host=db user=nova password='a b\\'c' dbname=nova", "a b'c"),
    ("postgresql://nova@db.internal/nova?password=hun%40ter2&sslmode=require", SECRET),
])
def test_libpq_args_moves_the_password_to_the_environment(dsn: str, password: str) -> None:
    clean, env = libpq_args(dsn)
    assert env == {"PGPASSWORD": password}
    assert "hun" not in clean and "ter2" not in clean and "a b" not in clean
    assert "db" in clean and "nova" in clean


def test_a_dsn_without_a_password_is_unchanged() -> None:
    assert libpq_args("postgresql://nova@db/nova") == ("postgresql://nova@db/nova", {})
    assert libpq_args("host=db dbname=nova") == ("host=db dbname=nova", {})


@pytest.mark.parametrize("dsn", [
    f"postgresql://nova:a/{SECRET}@db.internal/nova",  # an unescaped / ? # in the password
    f"postgresql://nova:a?{SECRET}@db.internal/nova",
    f"postgresql://nova:a#{SECRET}@db.internal/nova",
    f"postgresql://do/main:{SECRET}@db.internal/nova",
    f'"postgresql://nova:{SECRET}@db.internal/nova"',
])
def test_a_malformed_url_is_not_echoed_in_part(dsn: str) -> None:
    assert redact_dsn(dsn) == "unknown/unknown"


def test_a_user_name_with_an_at_sign_keeps_host_and_database() -> None:
    assert redact_dsn(f"postgresql://us@er:{SECRET}@db.internal/nova") == "db.internal/nova"


@pytest.mark.parametrize(("dsn", "password", "clean"), [
    # An unescaped # or ? is part of the password for libpq, which looks for the "@" first.
    ("postgresql://nova:a#hidden@db/nova", "a#hidden", "postgresql://nova@db/nova"),
    ("postgresql://nova:a?hidden@db:5432/nova?sslmode=require", "a?hidden",
     "postgresql://nova@db:5432/nova?sslmode=require"),
    # A character that urlsplit refuses in a host and libpq accepts in a password.
    ("postgresql://nova:hidden\u2100@db/nova", "hidden\u2100", "postgresql://nova@db/nova"),
    ("host=db password=hidden://x dbname=nova", "hidden://x", "host=db dbname=nova"),
    # libpq: a "+" is a plus, and the query wins over the user info.
    ("postgresql://nova@db/nova?password=hid+den&options=-c%20a%3Db", "hid+den",
     "postgresql://nova@db/nova?options=-c%20a%3Db"),
    ("postgresql://nova:other@db/nova?password=hidden", "hidden", "postgresql://nova@db/nova"),
    ("postgresql://nova@db/nova?password=hid@den", "hid@den", "postgresql://nova@db/nova"),
    ("postgresql://:hidden@db?application_name=me@h", "hidden",
     "postgresql://db?application_name=me%40h"),
    ("postgresql://nova:hidden@db/nova?sslrootcert=/home/me@corp/ca.pem", "hidden",
     "postgresql://nova@db/nova?sslrootcert=/home/me%40corp/ca.pem"),
    # The value of a password is never read as pairs.
    ("host=db password=a;password=hidden", "a;password=hidden", "host=db"),
    ("postgresql://nova:a;password=hidden@db/nova", "a;password=hidden",
     "postgresql://nova@db/nova"),
    ("postgresql://us@er:hidden@db/nova", "hidden", "postgresql://us%40er@db/nova"),
    ("postgres://:hidden@[::1]:5432,b:1/nova", "hidden", "postgres://[::1]:5432,b:1/nova"),
])
def test_libpq_args_reads_a_dsn_as_libpq_does(dsn: str, password: str, clean: str) -> None:
    assert libpq_args(dsn) == (clean, {"PGPASSWORD": password})


@pytest.mark.parametrize("dsn", [
    "postgresql://nova@db:5432/nova?application_name=me@host&sslmode=require",
    "postgresql:///nova?host=/run/postgresql",
    "postgresql:///nova?host=@socket",
    "postgresql://nova@db/nova?sslcert=/home/me@corp/c.pem&sslkey=/home/me@corp/k.pem",
    "postgresql://nova@db/nova?passfile=/home/me@corp/pass&options=-capp.user%3Dme@corp",
    "postgresql://%2Frun%2Fpostgresql/nova",
    "postgresql://nova@db/no%40va",
    "postgresql://nova@db/no%3Ava",
    "postgresql://nova@db/region%3Deu",
    "postgresql://nova@db/password_store",
    "host=db dbname='key=1 password'",
    "host=db port=5432 sslmode=require options='-c password_encryption=md5 -c app.password=x'",
    "host=db user=password application_name='nova; a=b' sslrootcert=/etc/password/ca.pem",
    "postgresql://password@db/nova?options=-c%20app.password%3Dx&application_name=a;b%3Dc",
    "postgresql://a:1,b:,[::1]:3/nova",
    "postgresql://",
    "host=a,b,c port=5432,,5433",
    "host=a,b port=' 5432 , 5433 '",
    "host=db port=''",
    "host=db user=a;b",
    "host=db user=a=b;c",
    "postgresql:///nova?host=a,b&port=1%2C2&connect_timeout=-1",
    "hostaddr=fe80::1%eth0 require_auth=!md5,!password target_session_attrs=read-write",
])
def test_a_url_without_a_password_is_unchanged(dsn: str) -> None:
    assert libpq_args(dsn) == (dsn, {})


def test_an_at_sign_in_a_keyword_host_or_database_name_is_kept() -> None:
    dsn = "host=@socket dbname=no@va"
    assert libpq_args(dsn) == (dsn, {})
    assert redact_dsn(dsn) == "@socket/no@va"


REFUSED = [
    "postgresql://nova:a/hidden@db/nova",
    "postgresql://nova:1/hidden@db/nova",
    "postgresql://nova:1/a?b=hidden@db/nova",
    "postgresql://nova:p@a/hidden@db/nova",
    "postgresql://nova:p@a?hidden@db/nova",
    "postgresql://nova:hidden",
    "postgresql://nova%3Ahidden%40db/nova",
    "postgresql://db?user=nova&password=hidden@x/nova",
    "postgresql://nova@db/nova?PASSWORD=hidden",
    "postgresql+psycopg://nova:hidden@db/nova?sslmode=require",
    "host=db PASSWORD=hidden dbname=nova",
    '"postgresql://nova:hidden@db/nova?a=b"',
    # libpq takes the whole value for the name, and its errors and the arguments repeat it.
    "dbname=postgresql://nova:hidden@db/nova",
    "host=db dbname='postgresql://db/nova?password=hidden'",
    "host=nova:hidden@db dbname=nova",
    "dbname=nova:hidden@db/nova",
    "postgresql://db/?dbname=postgresql%3A%2F%2Fnova%3Ahidden%40db/nova",
    "postgresql:///nova?host=nova:hidden@db",
    "postgresql://db/postgresql%3A%2F%2Fnova%3Ahidden%40db%2Fnova",
    "postgresql://db/postgresql://nova:hidden%40db/nova",
    "postgresql://nova@db/nova%3Ahidden%40db?sslmode=require",
    "dbname='host=db password=hidden'",
    r"host=db dbname='host=db Password = \'hidden\''",
    "host=db dbname=nova;pwd=hidden",
    "host='db sslpassword=hidden' dbname=nova",
    "postgresql://db/host%3Ddb%20password%3Dhidden",
    "postgresql://db/nova&password=hidden",
    "postgresql://db/?dbname=host%3Ddb%20password%3Dhidden",
    "postgresql://host%3Ddb%20password%3Dhidden/nova",
    # Pairs with another separator than a space: libpq reads one value and repeats it.
    "port=5432;password=hidden",
    "sslmode=require;password=hidden",
    "host=db port=5432;user=nova;Password=hidden",
    "user=nova;password=hidden host=db",
    "host=db connect_timeout=2&pwd=hidden",
    "host=db application_name=nova,password=hidden",
    "host=db sslrootcert=/etc/ca.pem;password=hidden",
    "host=db options='-c a=b;password=hidden'",
    "host=db sslpassword=other;password=hidden",
    "postgresql://nova@db/nova?sslmode=require;password=hidden",
    "postgresql://nova@db/nova?port=5432%3Bpassword%3Dhidden",
    "postgresql://nova;password=hidden@db/nova",
    # A misspelled secret, in a key whose value has a fixed form.
    "port=5432;pass=hidden",
    "port=5432;passphrase=hidden",
    "host=db;port=5432;pass=hidden",
    "host=db;pass=hidden",
    "user=nova;pass=hidden",
    "user=nova;pass-word=hidden host=db",
    "host='db; pass = hidden'",
    "postgresql://nova;pass=hidden@db/nova",
    "postgresql://nova%3Bpass%3Dhidden@db/nova",
    "postgresql://nova@db;pass=hidden/nova",
    "postgresql://nova@/nova?host=db;pass=hidden",
    "port=5432;password:hidden",
    "port=5432;password%3Dhidden",
    "port=5432;user=nova:hidden",
    "host=db port='5432 hidden'",
    "host=db port=5432,hidden",
    "sslmode=require;pass:hidden",
    "host=db connect_timeout=2&pass:hidden",
    "host=db keepalives=pass=hidden",
    "hostaddr=10.0.0.1;pass:hidden",
    "postgresql://nova@db/nova?port=5432;pass:hidden",
    "postgresql://nova@db/nova?sslmode=require%3Bpass%3Dhidden",
]


@pytest.mark.parametrize("dsn", REFUSED)
def test_a_dsn_whose_password_cannot_be_located_is_refused(dsn: str) -> None:
    """Passed on, it would show the password in the arguments of the client tool."""
    with pytest.raises(ValueError, match="DSN") as caught:
        libpq_args(dsn)
    assert "hidden" not in str(caught.value)
    assert "hidden" not in redact_dsn(dsn)


def test_redaction_reads_a_keyword_password_that_looks_like_a_url() -> None:
    assert redact_dsn("host=db password=hidden://x dbname=nova") == "db/nova"


@pytest.mark.parametrize(("dsn", "spellings"), [
    ("postgresql://nova:a#hidden@db/nova", ["a#hidden"]),
    ("postgresql://nova:a%23b@db/nova?password=c%23d", ["a%23b", "a#b", "c%23d", "c#d"]),
    ("postgresql://nova@db/nova?sslpassword=key%20word", ["key%20word", "key word"]),
    ("host=db password=one sslpassword=two", ["one", "two"]),
    ("host=db oauth_client_secret=one scram_client_key=two scram_server_key=three",
     ["one", "two", "three"]),
    ("postgresql://db/nova?oauth_client_secret=a%23b", ["a%23b", "a#b"]),
])
def test_every_spelling_of_a_secret_is_known(dsn: str, spellings: list[str]) -> None:
    from novafabric.storage._postgres import dsn_secrets

    found = dsn_secrets(dsn)
    assert found is not None
    assert set(found) == {dsn, *spellings}
    assert found == sorted(found, key=len, reverse=True)


@pytest.mark.parametrize("dsn", [
    "postgresql://nova:p@hidden@127.0.0.1:1/nova?connect_timeout=2", *REFUSED,
])
def test_no_error_text_is_shown_when_libpq_reads_the_password_elsewhere(dsn: str) -> None:
    """libpq ends the password at the first "@", so its text names the rest as the host."""
    from novafabric.backup import create
    from novafabric.storage import _postgres

    class OperationalError(Exception):
        pass

    error = OperationalError("failed to resolve host 'hidden@127.0.0.1'")
    for shown in (
        create._database_error_text(error, dsn),
        _postgres.connect_failure(object(), dsn, error),
        _postgres._read_failure(dsn, error),
    ):
        assert "hidden" not in shown
    assert "pairs with spaces" in create._database_error_text(error, dsn)
    assert "pairs with spaces" in _postgres.connect_failure(object(), dsn, error)


def test_every_option_that_libpq_marks_as_secret_is_known() -> None:
    psycopg = pytest.importorskip("psycopg")
    from novafabric._dsn import _SECRET_KEYS

    marked = {o.keyword.decode() for o in psycopg.pq.Conninfo.get_defaults() if o.dispchar == b"*"}
    assert "password" in marked
    assert marked <= _SECRET_KEYS


def test_restore_does_not_show_a_password_with_an_at_sign() -> None:
    pytest.importorskip("psycopg")
    from novafabric.backup import restore

    with pytest.raises(restore.RestoreError) as caught:
        restore._check_target_db(
            "postgresql://nova:p@hidden@127.0.0.1:1/nova?connect_timeout=2", force=False
        )
    assert "hidden" not in str(caught.value)
    assert "percent-encode" in str(caught.value)


def test_pg_dump_argv_carries_no_password(tmp_path: Path) -> None:
    from novafabric.backup import create

    seen: dict[str, Any] = {}

    def fake(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        seen["argv"], seen["env"] = argv, kwargs.get("env") or {}
        Path(argv[argv.index("--file") + 1]).write_bytes(b"PGDMP")
        return subprocess.CompletedProcess(argv, 0, "", "")

    with patch.object(create.shutil, "which", return_value="/usr/bin/pg_dump"), \
            patch.object(create.subprocess, "run", side_effect=fake):
        create._run_pg_dump(f"postgresql://nova:{SECRET.replace('@', '%40')}@db/nova", tmp_path / "d")
    assert not any("ter2" in a for a in seen["argv"])
    assert seen["env"]["PGPASSWORD"] == SECRET


@pytest.mark.parametrize("dsn", [
    "port=5432;password=hidden", "sslmode=require;password=hidden",
    "port=5432;pass=hidden", "sslmode=require;pass:hidden",
])
def test_pg_dump_is_not_started_with_a_password_in_another_value(tmp_path: Path, dsn: str) -> None:
    from novafabric.backup import create

    with patch.object(create.shutil, "which", return_value="/usr/bin/pg_dump"), \
            patch.object(create.subprocess, "run") as run, \
            pytest.raises(create.BackupCreateError, match="with spaces") as caught:
        create._run_pg_dump(dsn, tmp_path / "d")
    run.assert_not_called()
    assert "hidden" not in str(caught.value)


def test_the_migration_banner_shows_no_password() -> None:
    from novafabric.metadata_store import cli as ms_cli

    assert "hunter2" not in ms_cli._redact_dsn("host=db user=nova password=hunter2 dbname=nova")
    assert "ss" not in ms_cli._redact_dsn("postgresql://nova:p@ss@db/x")
