"""Merkle-log locations: libpq keyword DSNs and ``@`` in passwords (review trust-evidence-16).

``merkle_db: "host=db user=nova password=hunter2 dbname=x"`` (a form psycopg
accepts) became ``Path(...)``, so sealing created a SQLite file in the current
directory named after the password. ``redact_location`` stopped the password at
its first ``@``: ``postgresql://nova:s3cr@t@db/x`` printed ``…:***@t@db/x``.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.capture.finalize import _refuse_log_inside
from novafabric.cli.main import app
from novafabric.trust.novaseal.config import SealConfigError, _parse_previous_merkle_dbs
from novafabric.trust.novaseal.log_location import (
    MerkleLocationError,
    is_plain_path,
    normalize_location,
    redact_location,
    shown_location,
)
from novafabric.trust.novaseal.merkle import (
    MerkleError,
    MerkleLog,
    open_existing_merkle_log,
    open_merkle_log,
)


@pytest.mark.parametrize(
    "dsn",
    [
        "host=db user=nova password=hunter2 dbname=x",
        "dbname=nova",
        "  user=nova host=db",
        "host=db port=5432 password='a b'",
    ],
)
def test_a_libpq_keyword_dsn_is_refused_never_a_file(dsn: str) -> None:
    with pytest.raises(MerkleLocationError) as exc:
        normalize_location(dsn)
    assert "hunter2" not in str(exc.value) and "a b" not in str(exc.value)
    assert "postgresql://" in str(exc.value)


@pytest.mark.parametrize(
    ("url", "shown"),
    [
        ("postgresql://nova:s3cr@t@db/x", "postgresql://nova:***@db/x"),
        ("postgres://nova:p@ss@w0rd@db:5432/x?sslmode=require", "postgres://nova:***@db:5432/x?sslmode=require"),
        ("postgresql://nova:plain@db/x", "postgresql://nova:***@db/x"),
        ("postgresql://nova@db/x", "postgresql://nova@db/x"),
    ],
)
def test_the_whole_password_is_redacted(url: str, shown: str) -> None:
    assert redact_location(url) == shown


@pytest.mark.parametrize("path", ["/var/lib/nova/merkle.db", "logs/merkle=v2.db", "~/merkle.db"])
def test_ordinary_paths_still_resolve_to_files(path: str) -> None:
    assert not isinstance(normalize_location(path), str)


_PASSWORD = "NOTREAL" + "pw0rd"


@pytest.mark.parametrize(
    "location",
    [
        f" postgresql://u:{_PASSWORD}@h/db",
        f'"postgresql://u:{_PASSWORD}@h/db"',
        f"postgresql://h/db?password={_PASSWORD}&sslmode=require",
        f"postgresql://h/db?sslmode=require&password={_PASSWORD}",
        f"host=h password={_PASSWORD}",
    ],
)
def test_no_spelling_shows_the_password(location: str) -> None:
    assert _PASSWORD not in redact_location(location)


@pytest.mark.parametrize("quote", ['"', "'"])
def test_a_quoted_dsn_is_refused_never_a_file(quote: str) -> None:
    with pytest.raises(MerkleLocationError) as exc:
        normalize_location(f"{quote}postgresql://u:{_PASSWORD}@h/db{quote}")
    assert _PASSWORD not in str(exc.value)


@pytest.mark.parametrize("delimiter", ["/", "?", "#"])
@pytest.mark.parametrize("scheme", ["postgresql", "postgres", "mysql"])
def test_a_password_with_a_url_delimiter_is_redacted(scheme: str, delimiter: str) -> None:
    url = f"{scheme}://nova:{_PASSWORD}{delimiter}tail@db:5432/x"
    assert redact_location(url) == f"{scheme}://nova:***@db:5432/x"


@pytest.mark.parametrize("location", ["user@db.internal", f"//u:{_PASSWORD}/x@h/db", "a@b.db"])
def test_anything_with_an_at_sign_is_not_a_plain_path(location: str) -> None:
    assert not is_plain_path(location)


def test_a_port_is_not_taken_for_a_password() -> None:
    assert redact_location("postgresql://db:5432/x?sslmode=require") == (
        "postgresql://db:5432/x?sslmode=require"
    )


@pytest.mark.parametrize(
    ("location", "shown"),
    [
        (f"postgresql://us@er:{_PASSWORD}@db:5432/x", "postgresql://us@er:***@db:5432/x"),
        (f"postgresql://me@corp.example:{_PASSWORD}@db/x", "postgresql://me@corp.example:***@db/x"),
        (f"postgresql://do/main:{_PASSWORD}@db/x", "postgresql://do/main:***@db/x"),
        (f"postgresql://us@er:p@{_PASSWORD}@db/x", "postgresql://us@er:***@db/x"),
        (f"postgresql:user:{_PASSWORD}@db/x", "postgresql:***@db/x"),
        (f"postgresql//user:{_PASSWORD}@db/x", "postgresql//user:***@db/x"),
        (f"//user:{_PASSWORD}@db/x", "//user:***@db/x"),
        (f"user:{_PASSWORD}@db:5432/x", "user:***@db:5432/x"),
        (f"us@er:{_PASSWORD}@db:5432/x", "us@er:***@db:5432/x"),
        # The last "@" is inside a password parameter: nothing after the colon is kept.
        (f"postgresql://db:5432/x?password=a@{_PASSWORD}", "postgresql://db:***@***"),
    ],
)
def test_a_malformed_address_shows_no_password(location: str, shown: str) -> None:
    assert redact_location(location) == shown


@pytest.mark.parametrize(
    "location",
    ["postgresql://nova@db:5432/x", "postgresql://me@corp@db:5432/x", "nova@db.internal/x"],
)
def test_an_address_without_a_password_is_unchanged(location: str) -> None:
    assert redact_location(location) == location


# Without a scheme "user:password@host" is a legal file name, so an existing file of that
# name is still read; a message that names it must not repeat the password.
@pytest.mark.parametrize(
    ("location", "shown"),
    [
        (f"nova:{_PASSWORD}@dbhost", "nova:***@dbhost"),
        (f"nova:{_PASSWORD}@dbhost:5432/nova", "nova:***@dbhost:5432/nova"),
        (f"nova:ab/{_PASSWORD}@dbhost/nova", "nova:***@dbhost/nova"),
        (f"me@srv:{_PASSWORD}@dbhost", "me@srv:***@dbhost"),
        (f":{_PASSWORD}@dbhost", ":***@dbhost"),
    ],
)
def test_a_location_without_a_scheme_is_shown_masked(location: str, shown: str) -> None:
    assert shown_location(location) == shown
    assert shown_location(Path(location)) == shown


@pytest.mark.parametrize(
    "path",
    [
        "/var/lib/nova/merkle.db",
        "/data/run-10:30/user@host/merkle.db",
        "logs/run-10:30/user@host.db",
        "./name:x@y.db",
        "team@example/merkle.db",
        "merkle:v2.db",
    ],
)
def test_an_ordinary_path_is_shown_as_it_is(path: str) -> None:
    assert shown_location(path) == path


def test_a_log_that_is_not_one_is_named_without_the_password(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    name = f"nova:{_PASSWORD}@dbhost"
    sqlite3.connect(name).execute("CREATE TABLE other (x)").connection.close()
    with pytest.raises(MerkleError) as exc:
        MerkleLog(Path(name), read_only=True)
    assert "nova:***@dbhost" in str(exc.value) and _PASSWORD not in str(exc.value)


@pytest.mark.parametrize(
    "location",
    [
        f"nova:{_PASSWORD}@dbhost",
        f"nova:{_PASSWORD}@dbhost:5432/nova",
        f"nova:ab/{_PASSWORD}@dbhost/nova",
        f"me@srv:{_PASSWORD}@dbhost",
    ],
)
def test_an_address_without_a_scheme_is_refused_before_anything_is_created(
    location: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    for open_it in (open_merkle_log, normalize_location, lambda v: MerkleLog(Path(v))):
        with pytest.raises(MerkleLocationError) as exc:
            open_it(location)
        assert "postgresql://" in str(exc.value) and _PASSWORD not in str(exc.value)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("form", ["./{name}", "{cwd}/{name}"])
def test_an_explicit_path_of_that_shape_is_still_a_file(
    form: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    location = normalize_location(form.format(name="name:x@y.db", cwd=tmp_path))
    # A resolved location is read again from its string form, which stays accepted.
    open_merkle_log(str(location)).close()
    assert (tmp_path / "name:x@y.db").is_file()


def test_an_existing_file_of_that_name_is_read_and_never_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    name = f"nova:{_PASSWORD}@dbhost"
    log = MerkleLog(tmp_path / name)
    log.append({"event": "e"})
    log.close()
    before = (tmp_path / name).read_bytes()

    existing = open_existing_merkle_log(name, read_only=True)
    assert isinstance(existing, MerkleLog)
    assert existing.verify_consistency().leaf_count == 1
    existing.close()
    with pytest.raises(MerkleLocationError) as exc:
        open_merkle_log(name)
    assert _PASSWORD not in str(exc.value)
    assert (tmp_path / name).read_bytes() == before
    assert [p.name for p in tmp_path.iterdir()] == [name]


def test_the_command_line_refuses_it_with_one_masked_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(
        app, ["seal", "log", "verify", "--db", f"nova:{_PASSWORD}@dbhost"]
    )
    assert result.exit_code == 2, result.output
    assert result.output.startswith("error: ") and "nova:***@dbhost" in result.output
    assert _PASSWORD not in result.output
    assert list(tmp_path.iterdir()) == []


def test_an_ordinary_log_that_cannot_be_created_keeps_its_own_error(tmp_path: Path) -> None:
    (tmp_path / "f").write_text("x")
    with pytest.raises(OSError) as exc:
        open_merkle_log(tmp_path / "f" / "merkle.db")
    assert str(tmp_path / "f") in str(exc.value)


def test_a_log_inside_the_capsule_is_named_without_the_password(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "capsule.yaml").write_text("run_id: r\n")
    monkeypatch.chdir(tmp_path)
    location = Path(f"nova:{_PASSWORD}@dbhost")
    with pytest.raises(MerkleLocationError) as inside:
        MerkleLog(location)
    with pytest.raises(MerkleLocationError) as sealing:
        _refuse_log_inside(tmp_path, location)
    for exc in (inside, sealing):
        assert "nova:***@dbhost" in str(exc.value) and _PASSWORD not in str(exc.value)


def test_a_missing_log_is_named_without_the_password(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "capsule.yaml").write_text("run_id: r\n")
    location = f"nova:{_PASSWORD}@dbhost"
    result = CliRunner().invoke(
        app, ["ledger", "verify", str(tmp_path), "--merkle-db", location]
    )
    assert result.exit_code == 2 and "nova:***@dbhost" in result.output
    assert _PASSWORD not in result.output
    with pytest.raises(SealConfigError) as exc:
        _parse_previous_merkle_dbs({"previous_merkle_dbs": [location]})
    assert _PASSWORD not in str(exc.value)
@pytest.mark.parametrize(
    ("location", "shown"),
    [
        (f"postgresql://db/x?pass%77ord={_PASSWORD}", "postgresql://db/x?password=***"),
        (
            f"postgresql://db/x?sslmode=require&%70assword={_PASSWORD}",
            "postgresql://db/x?sslmode=require&password=***",
        ),
        (f"postgresql://db/x?sslpass%57ord={_PASSWORD}", "postgresql://db/x?sslpassWord=***"),
        # The last "@" is inside that parameter, as with the name spelled out.
        (f"postgresql://db:5432/x?pass%77ord=a@{_PASSWORD}", "postgresql://db:***@***"),
        ("postgresql://db/x?application%5Fname=nova", "postgresql://db/x?application%5Fname=nova"),
    ],
)
def test_a_percent_encoded_password_name_is_read_as_libpq_reads_it(
    location: str, shown: str,
) -> None:
    assert redact_location(location) == shown
