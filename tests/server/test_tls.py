"""First-party listener TLS (ADR-0241 slice 1).

Covers the three layers the slice adds: config parsing + env overrides
(ADR-0029's documented ``tls.*`` / ``NOVA_TLS_*`` names, real for the first
time), fail-closed launch validation (missing material, world-readable key),
and two genuine HTTPS round-trips: uvicorn serving the real server app with a
self-signed certificate, and ``nova server start`` itself, in its own process,
with a certificate from a throwaway CA. For the second one, only a client that
trusts that CA gets an answer.
"""

from __future__ import annotations

import datetime
import http.client
import ipaddress
import os
import socket
import ssl
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from novafabric.server.config import (
    ServerConfig,
    TlsConfig,
    TlsConfigError,
    check_tls_config,
)


def _self_signed(tmp_path: Path, hostname: str = "127.0.0.1") -> tuple[Path, Path]:
    key = ec.generate_private_key(ec.SECP256R1())
    key_path = tmp_path / "tls.key"
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    key_path.chmod(0o600)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, hostname)])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(hostname))]),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    cert_path = tmp_path / "tls.crt"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return cert_path, key_path


class TestConfig:
    def test_default_is_off(self) -> None:
        cfg = ServerConfig()
        assert cfg.tls.enabled is False
        check_tls_config(cfg.tls)  # no-op when disabled

    def test_env_overrides(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        cert, key = _self_signed(tmp_path)
        monkeypatch.setenv("NOVA_TLS_ENABLED", "1")
        monkeypatch.setenv("NOVA_TLS_CERT_PATH", str(cert))
        monkeypatch.setenv("NOVA_TLS_KEY_PATH", str(key))
        cfg = ServerConfig()
        assert cfg.tls.enabled is True
        assert cfg.tls.cert_path == str(cert)
        check_tls_config(cfg.tls)  # valid material passes

    def test_enabled_without_paths_fails_closed(self) -> None:
        with pytest.raises(TlsConfigError, match="requires both"):
            check_tls_config(TlsConfig(enabled=True))

    def test_missing_files_fail_closed(self, tmp_path: Path) -> None:
        with pytest.raises(TlsConfigError, match="does not exist"):
            check_tls_config(
                TlsConfig(
                    enabled=True,
                    cert_path=str(tmp_path / "no.crt"),
                    key_path=str(tmp_path / "no.key"),
                )
            )

    def test_world_readable_key_fails_closed(self, tmp_path: Path) -> None:
        cert, key = _self_signed(tmp_path)
        key.chmod(0o644)
        with pytest.raises(TlsConfigError, match="chmod 600"):
            check_tls_config(
                TlsConfig(enabled=True, cert_path=str(cert), key_path=str(key))
            )


class TestServeCliValidation:
    def test_serve_refuses_half_configured_tls(self, tmp_path: Path) -> None:
        from typer.testing import CliRunner

        from novafabric.cli.main import app

        cert, _key = _self_signed(tmp_path)
        result = CliRunner().invoke(
            app, ["serve", "--experimental", "--tls-cert", str(cert)]
        )
        assert result.exit_code == 2
        assert "TLS configuration error" in result.output


@pytest.mark.timeout(60)
def test_real_https_roundtrip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """uvicorn serves the real server app over HTTPS; a client pinned to the
    self-signed cert gets 200 from /livez. Plain HTTP against the same port
    fails — the listener is not accidentally plaintext."""
    httpx = pytest.importorskip("httpx")
    uvicorn = pytest.importorskip("uvicorn")

    from novafabric.server.app import create_app

    cert, key = _self_signed(tmp_path)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]

    cfg = ServerConfig(insecure_no_auth=True, db_path=str(tmp_path / "r.db"))
    app = create_app(cfg)
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host="127.0.0.1",
            port=port,
            log_level="error",
            ssl_certfile=str(cert),
            ssl_keyfile=str(key),
        )
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 30
        last_exc: Exception | None = None
        while time.monotonic() < deadline:
            try:
                resp = httpx.get(
                    f"https://127.0.0.1:{port}/livez", verify=str(cert), timeout=2.0
                )
                break
            except Exception as exc:  # noqa: BLE001 — startup polling
                last_exc = exc
                time.sleep(0.1)
        else:
            raise AssertionError(f"HTTPS server never came up: {last_exc}")
        assert resp.status_code == 200

        with pytest.raises(Exception):  # noqa: B017 — any TLS/protocol error is a pass
            httpx.get(f"http://127.0.0.1:{port}/livez", timeout=2.0)
    finally:
        server.should_exit = True
        thread.join(timeout=10)


class _Ca:
    """A throwaway certificate authority. Every one has the same name, so a client can tell
    two of them apart only by checking the signature, not by comparing issuer names."""

    NAME = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "NovaFabric test CA")])

    def __init__(self, directory: Path) -> None:
        directory.mkdir()
        self.directory = directory
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.path = directory / "ca.crt"
        cert = self._sign(self.key.public_key(), self.NAME, is_ca=True)
        self.path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))

    def _sign(
        self, public_key: ec.EllipticCurvePublicKey, subject: x509.Name, *, is_ca: bool
    ) -> x509.Certificate:
        now = datetime.datetime.now(datetime.timezone.utc)
        builder = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(self.NAME)
            .public_key(public_key)
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(minutes=5))
            .not_valid_after(now + datetime.timedelta(days=1))
            .add_extension(x509.BasicConstraints(ca=is_ca, path_length=None), critical=True)
            # Python 3.13 verifies strictly by default and wants these identifiers.
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(public_key), critical=False)
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(self.key.public_key()),
                critical=False,
            )
            .add_extension(
                x509.KeyUsage(
                    digital_signature=True, key_cert_sign=is_ca, crl_sign=is_ca,
                    content_commitment=False, key_encipherment=False, data_encipherment=False,
                    key_agreement=False, encipher_only=False, decipher_only=False,
                ),
                critical=True,
            )
        )  # fmt: skip
        if not is_ca:
            builder = builder.add_extension(
                x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
                critical=False,
            )
        return builder.sign(self.key, hashes.SHA256())

    def issue_server_cert(self) -> tuple[Path, Path]:
        key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "nova server")])
        cert_path, key_path = self.directory / "server.crt", self.directory / "server.key"
        cert = self._sign(key.public_key(), name, is_ca=False)
        cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        key_path.touch(mode=0o600)
        key_path.write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
        return cert_path, key_path


def _livez(port: int, ca: Path | None) -> int:
    """``GET /livez``: over TLS trusting only ``ca``, or over plain HTTP when it is ``None``."""
    conn: http.client.HTTPConnection
    if ca is None:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    else:
        context = ssl.create_default_context(cafile=str(ca))
        conn = http.client.HTTPSConnection("127.0.0.1", port, timeout=10, context=context)
    try:
        conn.request("GET", "/livez")
        return conn.getresponse().status
    finally:
        conn.close()


@pytest.mark.timeout(180)
def test_nova_server_start_answers_only_a_client_that_trusts_its_ca(tmp_path: Path) -> None:
    """The command an operator runs, configured by the documented ``NOVA_TLS_*`` variables."""
    pytest.importorskip("uvicorn")
    ca, other_ca = _Ca(tmp_path / "ca"), _Ca(tmp_path / "other-ca")
    cert, key = ca.issue_server_cert()
    home = tmp_path / "home"
    home.mkdir()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = {k: v for k, v in os.environ.items() if not k.startswith(("NOVA", "XDG_"))}
    env |= {
        "HOME": str(home),
        "NOVAFABRIC_HOME": str(home / ".novafabric"),
        "NOVA_TLS_ENABLED": "1",
        "NOVA_TLS_CERT_PATH": str(cert),
        "NOVA_TLS_KEY_PATH": str(key),
    }
    log = tmp_path / "server.log"
    with log.open("wb") as out:
        proc = subprocess.Popen(
            [sys.executable, "-m", "novafabric.cli.main", "server", "start",
             "--host", "127.0.0.1", "--port", str(port)],
            env=env, cwd=home, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
        )  # fmt: skip
    try:
        deadline = time.monotonic() + 120
        while True:  # wait for the port only: what it speaks is what the test asserts
            assert proc.poll() is None, f"exited {proc.returncode}: {log.read_text()[-2000:]}"
            assert time.monotonic() < deadline, f"never listened: {log.read_text()[-2000:]}"
            with socket.socket() as s:
                s.settimeout(1)
                if s.connect_ex(("127.0.0.1", port)) == 0:
                    break
            time.sleep(0.1)

        assert _livez(port, ca.path) == 200
        with pytest.raises(ssl.SSLCertVerificationError):
            _livez(port, other_ca.path)
        with pytest.raises((http.client.HTTPException, ConnectionError)):
            _livez(port, None)
        # the two refusals were not a server that had stopped answering
        assert _livez(port, ca.path) == 200
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=15)
