"""``nova serve`` and ``nova server start`` refuse unusable TLS files and tokens.

One line, exit 2, no token file written, and no secret in the message.
"""

from __future__ import annotations

import datetime
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from typer.testing import CliRunner

from novafabric._token_env import UnusableTokenError, read_token_env
from novafabric.cli.main import app
from novafabric.client import NovaFabricClient, NovaFabricConfigError
from novafabric.server.config import TlsConfig, TlsConfigError, check_tls_config
from novafabric.server.observability import SELF_TRACE_TOKEN_ENV

SERVE = ["serve", "--experimental", "--no-browser"]
SERVER = ["server", "start"]
SECRET = "tok" + "en-part"
#: What Python makes of the byte 0xff in a variable.
NOT_UTF8 = SECRET + "\udcff"


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "nf"))
    monkeypatch.chdir(tmp_path)


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(uvicorn, "run", lambda *args, **kwargs: calls.append(kwargs))
    return calls


def _pair(directory: Path, name: str, password: bytes | None = None) -> tuple[Path, Path]:
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + datetime.timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    cert_path, key_path = directory / f"{name}.crt", directory / f"{name}.key"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    encryption: serialization.KeySerializationEncryption = (
        serialization.BestAvailableEncryption(password)
        if password
        else serialization.NoEncryption()
    )
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, encryption
        )
    )
    key_path.chmod(0o600)
    return cert_path, key_path


def _broken(directory: Path, case: str) -> tuple[Path, Path, str]:
    """A certificate, a key and the words the refusal must hold."""
    cert, key = _pair(directory, "good")
    if case == "garbage certificate":
        cert.write_text(SECRET)
        return cert, key, "is not a PEM certificate"
    if case == "garbage key":
        key.write_text(SECRET)
        return cert, key, "is not a PEM private key"
    if case == "damaged key":
        lines = key.read_text().splitlines()
        key.write_text("\n".join([lines[0], SECRET, lines[-1]]) + "\n")
        return cert, key, "cannot be loaded"
    if case == "key of another certificate":
        return cert, _pair(directory, "other")[1], "is not the private key of"
    if case == "encrypted key":
        return *_pair(directory, "locked", b"pass" + b"word"), "is encrypted"
    if case == "unreadable certificate":
        cert.chmod(0o000)
        return cert, key, "is not readable (Permission denied)"
    raise AssertionError(case)


CASES = [
    "garbage certificate",
    "garbage key",
    "damaged key",
    "key of another certificate",
    "encrypted key",
    "unreadable certificate",
]


def _refused(args: list[str], *words: str) -> str:
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 2, (result.exit_code, result.output, result.exception)
    assert isinstance(result.exception, SystemExit)
    output = " ".join(result.output.split())
    for word in words:
        assert word in output, output
    assert SECRET not in output
    return result.output


def _wrote_no_token(tmp_path: Path) -> bool:
    home = tmp_path / "nf"
    return not (home / ".serve-token").exists() and not (home / ".server-token").exists()


@pytest.mark.parametrize("case", CASES)
def test_check_refuses_an_unusable_pair(tmp_path: Path, case: str) -> None:
    cert, key, words = _broken(tmp_path, case)
    if case == "unreadable certificate" and _can_read(cert):
        pytest.skip("this user reads every file")
    with pytest.raises(TlsConfigError) as caught:
        check_tls_config(TlsConfig(enabled=True, cert_path=str(cert), key_path=str(key)))
    assert words in str(caught.value)
    assert SECRET not in str(caught.value)


def _can_read(path: Path) -> bool:
    try:
        path.read_bytes()
    except PermissionError:
        return False
    return True


@pytest.mark.parametrize("case", ["garbage certificate", "encrypted key"])
def test_serve_refuses_before_the_token(
    tmp_path: Path, started: list[dict[str, Any]], case: str
) -> None:
    cert, key, words = _broken(tmp_path, case)
    _refused([*SERVE, "--tls-cert", str(cert), "--tls-key", str(key)], words)
    assert not started
    assert _wrote_no_token(tmp_path)


@pytest.mark.parametrize("case", ["garbage key", "key of another certificate"])
def test_server_start_refuses_before_the_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, started: list[dict[str, Any]], case: str
) -> None:
    cert, key, words = _broken(tmp_path, case)
    monkeypatch.setenv("NOVA_TLS_ENABLED", "1")
    monkeypatch.setenv("NOVA_TLS_CERT_PATH", str(cert))
    monkeypatch.setenv("NOVA_TLS_KEY_PATH", str(key))
    output = _refused(SERVER, words)
    assert len(output.strip().splitlines()) == 1
    assert not started
    assert _wrote_no_token(tmp_path)


def test_a_good_pair_and_token_start_both_servers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, started: list[dict[str, Any]]
) -> None:
    cert, key = _pair(tmp_path, "good")
    monkeypatch.setenv("NOVA_TLS_ENABLED", "1")
    monkeypatch.setenv("NOVA_TLS_CERT_PATH", str(cert))
    monkeypatch.setenv("NOVA_TLS_KEY_PATH", str(key))
    monkeypatch.setenv("NOVAFABRIC_SERVE_TOKEN", SECRET)
    monkeypatch.setenv("NOVAFABRIC_SERVER_TOKEN", SECRET)
    for args in (SERVE, SERVER):
        result = CliRunner().invoke(app, args)
        assert result.exit_code == 0, (args, result.output, result.exception)
    assert [call["ssl_certfile"] for call in started] == [str(cert), str(cert)]
    assert (tmp_path / "nf" / ".serve-token").read_text().strip() == SECRET
    assert (tmp_path / "nf" / ".server-token").read_text().strip() == SECRET


@pytest.mark.parametrize(
    ("args", "variable"),
    [
        (SERVE, "NOVAFABRIC_SERVE_TOKEN"),
        (SERVER, "NOVAFABRIC_SERVER_TOKEN"),
        (SERVER, "NOVAFABRIC_SCIM_TOKEN"),
        (SERVER, SELF_TRACE_TOKEN_ENV),
        (["server", "flush-jwks-cache"], "NOVA_ADMIN_TOKEN"),
        (["server", "revoke-token", "abc", "--server", "http://127.0.0.1:1"], "NOVA_ADMIN_TOKEN"),
    ],
)
def test_a_token_that_is_not_utf8_is_refused(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    started: list[dict[str, Any]],
    args: list[str],
    variable: str,
) -> None:
    monkeypatch.setenv(variable, NOT_UTF8)
    output = _refused(args, f"error: {variable} is not valid UTF-8")
    assert output.strip().splitlines()[-1].startswith("error:")
    assert not started
    assert _wrote_no_token(tmp_path)


def test_a_token_no_header_can_carry_is_refused_without_showing_it() -> None:
    _refused(["server", "flush-jwks-cache", "--token", f"{SECRET}\nx"], "--token holds")


@pytest.mark.parametrize("variable", ["NOVAFABRIC_API_KEY", "NOVAFABRIC_TOKEN"])
def test_the_client_refuses_it_as_a_config_error(
    monkeypatch: pytest.MonkeyPatch, variable: str
) -> None:
    monkeypatch.setenv(variable, NOT_UTF8)
    with pytest.raises(NovaFabricConfigError, match=variable) as caught:
        NovaFabricClient("http://127.0.0.1:1/v0")
    assert SECRET not in str(caught.value)


def test_the_collector_refuses_it(monkeypatch: pytest.MonkeyPatch) -> None:
    from novafabric.collector_app.app import TOKEN_ENV, create_collector_app

    monkeypatch.setenv(TOKEN_ENV, NOT_UTF8)
    with pytest.raises(UnusableTokenError, match=TOKEN_ENV):
        create_collector_app()


def test_a_usable_token_is_read_as_it_was(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVA_ADMIN_TOKEN", f" {SECRET}\n")
    assert read_token_env("NOVA_ADMIN_TOKEN", header=True) == SECRET
    monkeypatch.delenv("NOVA_ADMIN_TOKEN")
    assert read_token_env("NOVA_ADMIN_TOKEN", header=True) == ""
