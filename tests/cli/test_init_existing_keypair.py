"""``nova init`` on an existing key pair that is incomplete, mismatched or a dangling link."""

from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import Result
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import (
    BestAvailableEncryption,
    Encoding,
    NoEncryption,
    PrivateFormat,
    load_pem_private_key,
)
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path / "user"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "nf"))
    assert runner.invoke(app, ["init"]).exit_code == 0
    return tmp_path / "nf"


def _private(home: Path) -> Path:
    return home / "keys" / "signing_key.pem"


def _public(home: Path) -> Path:
    return home / "keys" / "signing_key.pub.pem"


def _init(*args: str) -> Result:
    result = runner.invoke(app, ["init", *args])
    assert result.exception is None or isinstance(result.exception, SystemExit), result.exception
    return result


def _refused(*words: str) -> None:
    result = _init()
    assert result.exit_code == 1, result.output
    assert "Already initialized" not in result.output
    for word in words:
        assert word in result.output


def test_a_missing_public_key_is_written_again(home: Path) -> None:
    private, public = _private(home).read_bytes(), _public(home).read_bytes()
    _public(home).unlink()
    result = _init()
    assert result.exit_code == 0, result.output
    assert _public(home).read_bytes() == public
    assert _private(home).read_bytes() == private


def test_a_damaged_public_key_is_refused(home: Path) -> None:
    _public(home).write_bytes(b"\xff\xfe")
    _refused("public key", "cannot be read")
    assert _public(home).read_bytes() == b"\xff\xfe"


def test_the_public_key_of_another_pair_is_refused(home: Path, tmp_path: Path) -> None:
    other = tmp_path / "other"
    assert _init("--home", str(other)).exit_code == 0
    _public(home).write_bytes(_public(other).read_bytes())
    _refused("does not belong to")


def test_a_key_that_cannot_sign_bundles_is_refused(home: Path) -> None:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    _private(home).write_bytes(
        key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
    )
    _refused("not an Ed25519 key")


def test_a_key_with_a_passphrase_is_left_alone(home: Path) -> None:
    key = load_pem_private_key(_private(home).read_bytes(), password=None)
    phrase = BestAvailableEncryption(b"pass" + b"phrase")
    _private(home).write_bytes(key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, phrase))
    assert "Already initialized" in _init().output


def test_a_link_to_nothing_at_the_key_is_refused_and_force_replaces_it(home: Path) -> None:
    _private(home).unlink()
    _private(home).symlink_to("gone.pem")
    _refused("cannot be read")
    result = _init("--force")
    assert result.exit_code == 0, result.output
    assert not _private(home).is_symlink()
    assert not (home / "keys" / "gone.pem").exists()
    assert _init().exit_code == 0


def test_a_public_key_whose_private_half_is_lost_is_archived(home: Path) -> None:
    lost = _public(home).read_bytes()
    _private(home).unlink()
    result = _init()
    assert result.exit_code == 0, result.output
    assert _public(home).read_bytes() != lost
    archived = list((home / "keys" / "archive").glob("*/signing_key.pub.pem"))
    assert [path.read_bytes() for path in archived] == [lost]


def test_a_directory_at_the_public_key_leaves_no_half_pair(tmp_path: Path) -> None:
    home = tmp_path / "new"
    _public(home).mkdir(parents=True)
    result = _init("--home", str(home))
    assert result.exit_code == 0, result.output
    assert _public(home).is_file()
    assert _init("--home", str(home)).exit_code == 0
