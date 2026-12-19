"""The Sigstore routes: no interactive sign-in, and nothing slow on the event loop.

A server has nobody at its browser: without an ambient OIDC credential the route
refuses at once, and it signs off the event loop with a time limit. ``nova seal
sign`` keeps the interactive flow. ``POST /api/seal/sigstore/verify`` fetches the
trust root over the network, so it too runs off the event loop with a time limit.

Every Sigstore entry point and ``webbrowser.open`` is a fake here, and outbound
connections are blocked: nothing contacts Sigstore or creates a Rekor entry.
"""

from __future__ import annotations

import asyncio
import socket
import threading
import webbrowser
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("sigstore")

import sigstore.models  # noqa: E402
import sigstore.oidc  # noqa: E402
import sigstore.sign  # noqa: E402
import sigstore.verify  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve import app as serve_app  # noqa: E402
from novafabric.trust.novaseal.sigstore_signer import SigstoreSigner  # noqa: E402

TOKEN = "sigstore-noninteractive-token"
HEADERS = {"host": "127.0.0.1:4321", "authorization": f"Bearer {TOKEN}"}
URL = "/api/seal/sigstore/sign"
RUN = "run-a"
_LOOPBACK = ("127.0.0.1", "::1", "localhost")


@pytest.fixture(autouse=True)
def _no_outbound_network(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    attempts: list[object] = []
    real_connect, real_lookup = socket.socket.connect, socket.getaddrinfo

    def connect(self: socket.socket, address: Any) -> None:
        if self.family != socket.AF_UNIX and address[0] not in _LOOPBACK:
            attempts.append(address)
            raise OSError("outbound network is blocked in this test")
        real_connect(self, address)

    def lookup(host: Any, *args: Any, **kwargs: Any) -> Any:
        if host not in (None, *_LOOPBACK):
            attempts.append(host)
            raise OSError("outbound network is blocked in this test")
        return real_lookup(host, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    yield
    assert attempts == []  # asserted here: the code under test may swallow the error


class _Bundle:
    def to_json(self) -> str:
        return '{"verificationMaterial": {"tlogEntries": [{"logIndex": "7"}]}}'


class _Sigstore:
    """What the fakes saw, and what they are told to do."""

    def __init__(self) -> None:
        self.token: str | None = None
        self.detect_error: Exception | None = None
        self.calls: list[str] = []
        self.signed: list[bytes] = []
        self.on_event_loop: bool | None = None
        self.started = threading.Event()
        self.release = threading.Event()
        self.release.set()
        self.finished = threading.Event()

    def verifier(self) -> Any:
        fake = self

        class _Verifier:
            def verify_artifact(self, data: bytes, _bundle: Any, _policy: Any) -> None:
                try:
                    asyncio.get_running_loop()
                    fake.on_event_loop = True
                except RuntimeError:
                    fake.on_event_loop = False
                fake.calls.append("verify")
                fake.started.set()
                fake.release.wait(timeout=5)  # bounded: a blocked loop must not hang
                fake.finished.set()

        return _Verifier()

    def detect_credential(self) -> str | None:
        self.calls.append("detect_credential")
        if self.detect_error is not None:
            raise self.detect_error
        return self.token

    def production(self) -> Any:
        self.calls.append("trust_config")
        config = type("SigningConfig", (), {"get_oidc_url": lambda _: "https://oidc.invalid"})
        return type("TrustConfig", (), {"signing_config": config()})()

    def issuer(self, url: str) -> Any:
        self.calls.append("issuer")
        identity_token = self.interactive_token
        return type("FakeIssuer", (), {"identity_token": lambda _: identity_token()})()

    def interactive_token(self) -> str:
        self.calls.append("interactive sign-in")
        return "interactive-identity"

    def from_trust_config(self, _config: Any) -> Any:
        fake = self

        class _Signer:
            def sign_artifact(self, data: bytes) -> _Bundle:
                try:
                    asyncio.get_running_loop()
                    fake.on_event_loop = True
                except RuntimeError:
                    fake.on_event_loop = False
                fake.started.set()
                fake.release.wait(timeout=5)  # bounded: a blocked loop must not hang
                fake.signed.append(data)
                fake.finished.set()
                return _Bundle()

        class _Context:
            @contextmanager
            def signer(self, _identity: Any) -> Iterator[_Signer]:
                yield _Signer()

        return _Context()


@pytest.fixture()
def fake(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Sigstore]:
    state = _Sigstore()
    opened: list[str] = []

    def no_browser(url: str, *args: Any, **kwargs: Any) -> bool:
        opened.append(url)
        raise AssertionError("webbrowser.open was called")

    monkeypatch.setattr(webbrowser, "open", no_browser)
    monkeypatch.setattr(sigstore.oidc, "detect_credential", state.detect_credential)
    monkeypatch.setattr(sigstore.oidc, "Issuer", state.issuer)
    monkeypatch.setattr(sigstore.oidc, "IdentityToken", lambda raw: raw)
    monkeypatch.setattr(sigstore.models.ClientTrustConfig, "production", state.production)
    monkeypatch.setattr(sigstore.sign.SigningContext, "from_trust_config", state.from_trust_config)
    monkeypatch.setattr(sigstore.verify.Verifier, "production", state.verifier)
    monkeypatch.setattr(sigstore.models.Bundle, "from_json", lambda raw: raw)
    yield state
    state.release.set()
    assert opened == []


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path / "userhome"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    cap = tmp_path / "runs" / RUN
    cap.mkdir(parents=True)
    (cap / "capsule.yaml").write_text(f"run_id: {RUN}\n")
    return tmp_path / "home"


@pytest.fixture()
def client(tmp_path: Path, home: Path) -> Iterator[TestClient]:
    app = serve_app.create_app(
        token=TOKEN, capsule_dir=tmp_path / "runs", db_path=tmp_path / "r.db", static_dir=None
    )
    with TestClient(app, raise_server_exceptions=False) as running:
        yield running


def _sign(client: TestClient) -> Any:
    return client.post(URL, headers=HEADERS, json={"capsule_id": RUN})


def _bundle(home: Path) -> Path:
    return home / "sigstore" / f"{RUN}.bundle.json"


def _assert_refused_without_signing_in(response: Any, fake: _Sigstore, home: Path) -> None:
    assert response.status_code == 503, response.text
    detail = response.json()["detail"]
    for part in (
        "ambient OIDC credential", "nothing was signed",
        f"nova seal sign <capsule_dir>/capsule.yaml --backend sigstore --capsule-id {RUN}",
    ):
        assert part in detail
    assert fake.calls == ["detect_credential"]  # no Sigstore request, no sign-in
    assert not _bundle(home).exists()


def test_without_an_ambient_credential_it_refuses_at_once(
    client: TestClient, fake: _Sigstore, home: Path
) -> None:
    _assert_refused_without_signing_in(_sign(client), fake, home)


def test_a_credential_that_cannot_be_obtained_is_the_same_refusal(
    client: TestClient, fake: _Sigstore, home: Path
) -> None:
    fake.detect_error = sigstore.oidc.IdentityError("token request failed for https://x.invalid")
    response = _sign(client)
    _assert_refused_without_signing_in(response, fake, home)
    assert "x.invalid" not in response.text


def test_with_an_ambient_credential_it_signs_off_the_event_loop(
    client: TestClient, fake: _Sigstore, home: Path
) -> None:
    fake.token = "ambient-token"
    response = _sign(client)
    assert response.status_code == 200, response.text
    assert response.json()["log_index"] == 7
    assert fake.signed == [f"run_id: {RUN}\n".encode()]
    assert fake.on_event_loop is False
    assert "issuer" not in fake.calls
    assert _bundle(home).is_file()


def test_the_server_answers_others_while_it_signs(
    client: TestClient, fake: _Sigstore, home: Path
) -> None:
    fake.token = "ambient-token"
    fake.release.clear()
    answers: list[Any] = []
    signing = threading.Thread(target=lambda: answers.append(_sign(client)))
    signing.start()
    assert fake.started.wait(timeout=5)
    assert client.get("/api/health", headers=HEADERS).status_code == 200
    assert not fake.finished.is_set()
    fake.release.set()
    signing.join(timeout=10)
    assert answers[0].status_code == 200


def test_a_slow_signing_times_out_and_blocks_a_second_one_until_it_ends(
    client: TestClient, fake: _Sigstore, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(serve_app, "SIGSTORE_SIGN_TIMEOUT_S", 0.2)
    fake.token = "ambient-token"
    fake.release.clear()
    first = _sign(client)
    assert first.status_code == 504, first.text
    assert "may still complete" in first.json()["detail"]
    second = _sign(client)
    assert second.status_code == 503
    assert "still running" in second.json()["detail"]
    assert fake.calls.count("detect_credential") == 1
    fake.release.set()
    assert fake.finished.wait(timeout=5)
    for _ in range(100):  # the late bundle is kept: Rekor already has its entry
        if _bundle(home).is_file():
            break
        threading.Event().wait(0.02)
    assert _bundle(home).is_file()
    assert _sign(client).status_code == 200


def test_a_missing_sigstore_package_is_501(
    client: TestClient, fake: _Sigstore, monkeypatch: pytest.MonkeyPatch
) -> None:
    def missing(*args: Any, **kwargs: Any) -> Any:
        raise ImportError("Sigstore backend requires the sigstore package.")

    monkeypatch.setattr(SigstoreSigner, "sign_artifact", missing)
    response = _sign(client)
    assert response.status_code == 501
    assert "novafabric[sigstore]" in response.json()["detail"]


def test_the_command_line_signer_still_signs_in_interactively(fake: _Sigstore) -> None:
    SigstoreSigner().sign_artifact(b"manifest")
    assert fake.calls == ["trust_config", "detect_credential", "issuer", "interactive sign-in"]
    assert fake.signed == [b"manifest"]


VERIFY_URL = "/api/seal/sigstore/verify"


@pytest.fixture()
def signed(home: Path) -> Path:
    bundle = _bundle(home)
    bundle.parent.mkdir(parents=True)
    bundle.write_text("{}")
    return bundle


def _verify(client: TestClient) -> Any:
    return client.post(VERIFY_URL, headers=HEADERS, json={"capsule_id": RUN})


def test_verification_runs_off_the_event_loop(
    client: TestClient, fake: _Sigstore, signed: Path
) -> None:
    response = _verify(client)
    assert response.status_code == 200, response.text
    assert response.json()["valid"] is True, response.text
    assert fake.on_event_loop is False


def test_the_server_answers_others_while_it_verifies(
    client: TestClient, fake: _Sigstore, signed: Path
) -> None:
    fake.release.clear()
    answers: list[Any] = []
    verifying = threading.Thread(target=lambda: answers.append(_verify(client)))
    verifying.start()
    assert fake.started.wait(timeout=5)
    assert client.get("/api/health", headers=HEADERS).status_code == 200
    assert not fake.finished.is_set()
    fake.release.set()
    verifying.join(timeout=10)
    assert answers[0].status_code == 200


def test_a_slow_verification_times_out_and_blocks_a_second_one_until_it_ends(
    client: TestClient, fake: _Sigstore, signed: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(serve_app, "SIGSTORE_VERIFY_TIMEOUT_S", 0.2)
    fake.release.clear()
    first = _verify(client)
    assert first.status_code == 504, first.text
    detail = first.json()["detail"]
    assert "Not verified" in detail and "valid" not in first.json()
    assert f"nova verify --backend sigstore --capsule-id {RUN} <capsule_dir>" in detail
    second = _verify(client)
    assert second.status_code == 503
    assert "still running" in second.json()["detail"]
    assert fake.calls.count("verify") == 1
    fake.release.set()
    assert fake.finished.wait(timeout=5)
    for _ in range(100):  # the thread is done a moment after the event is set
        third = _verify(client)
        if third.status_code != 503:
            break
        threading.Event().wait(0.02)
    assert third.status_code == 200
