"""The Sigstore routes: no interactive sign-in, and nothing slow on the event loop.

A server has nobody at its browser: without an ambient OIDC credential the route
refuses at once, and it signs off the event loop with a time limit. ``nova seal
sign`` keeps the interactive flow. A capsule is not signed twice while a signing of it
is in flight, so a retry cannot add a second public log entry.
``POST /api/seal/sigstore/verify`` uses the cached trust root when there is one and runs
off the event loop with a time limit. With none it fetches one, once for all who wait,
and not at all on an air-gapped server. Without a trust root a signature is not judged:
that is a 503, and exit 3 from ``nova verify``, never "invalid".

Every Sigstore entry point and ``webbrowser.open`` is a fake here, and outbound
connections are blocked: nothing contacts Sigstore or creates a Rekor entry.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import socket
import threading
import webbrowser
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest

pytest.importorskip("fastapi")
pytest.importorskip("sigstore")

import sigstore._internal.tuf as sdk_tuf  # noqa: E402  # private: an upgrade must fail here
import sigstore.models  # noqa: E402
import sigstore.oidc  # noqa: E402
import sigstore.sign  # noqa: E402
import sigstore.verify  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from typer.testing import CliRunner  # noqa: E402

from novafabric.cli.main import app as cli  # noqa: E402
from novafabric.promote import rekor_client  # noqa: E402
from novafabric.serve import app as serve_app  # noqa: E402
from novafabric.trust.novaseal import sigstore_signer  # noqa: E402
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
        self.offline: list[bool] = []
        self.fetch_error: Exception | None = None  # no network
        self.cache_error: Exception | None = None  # an unreadable cached root
        self.signature_error: Exception | None = None  # a bad signature
        self.fetch_started = threading.Event()
        self.fetch_release = threading.Event()
        self.fetch_release.set()
        self.fetch_done = threading.Event()

    def verifier(self, *, offline: bool = False) -> Any:
        fake = self
        fake.offline.append(offline)
        if not offline:  # the SDK refreshes its cache here
            fake.fetch_started.set()
            fake.fetch_release.wait(timeout=5)
        error = self.cache_error if offline else self.fetch_error
        if error is not None:
            raise error
        if not offline:
            _cache_a_trust_root()
            fake.fetch_done.set()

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
                if fake.signature_error is not None:
                    raise fake.signature_error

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
    state.fetch_release.set()
    assert opened == []


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path / "userhome"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    monkeypatch.delenv("NOVA_CAPTURE_LEVEL", raising=False)
    for name in (RUN, "run-b"):
        cap = tmp_path / "runs" / name
        cap.mkdir(parents=True)
        (cap / "capsule.yaml").write_text(f"run_id: {name}\n")
    return tmp_path / "home"


@pytest.fixture()
def client(tmp_path: Path, home: Path) -> Iterator[TestClient]:
    app = serve_app.create_app(
        token=TOKEN, capsule_dir=tmp_path / "runs", db_path=tmp_path / "r.db", static_dir=None
    )
    with TestClient(app, raise_server_exceptions=False) as running:
        yield running


def _sign(client: TestClient, run: str = RUN) -> Any:
    return client.post(URL, headers=HEADERS, json={"capsule_id": run})


def _wait_for_the_late_bundle(fake: _Sigstore, home: Path) -> None:
    fake.release.set()
    assert fake.finished.wait(timeout=5)
    for _ in range(100):  # the thread is done a moment after the fake returns
        if _bundle(home).is_file():
            return
        threading.Event().wait(0.02)
    raise AssertionError("the late bundle was not stored")


def _bundle(home: Path) -> Path:
    return home / "sigstore" / f"{RUN}.bundle.json"


def _assert_refused_without_signing_in(response: Any, fake: _Sigstore, home: Path) -> None:
    assert response.status_code == 503, response.text
    detail = response.json()["detail"]
    for part in (
        "ambient OIDC credential", "nothing was signed",
        f"nova seal sign '<capsule_dir>/capsule.yaml' --backend sigstore --capsule-id {RUN}",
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


def _time_out_a_signing(
    client: TestClient, fake: _Sigstore, monkeypatch: pytest.MonkeyPatch
) -> Any:
    monkeypatch.setattr(serve_app, "SIGSTORE_SIGN_TIMEOUT_S", 0.2)
    fake.token = "ambient-token"
    fake.release.clear()
    response = _sign(client)
    assert response.status_code == 504, response.text
    return response


def test_a_timeout_says_to_check_before_retrying_and_the_late_bundle_is_kept(
    client: TestClient, fake: _Sigstore, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    detail = _time_out_a_signing(client, fake, monkeypatch).json()["detail"]
    assert "may still complete" in detail
    assert "Check the capsule's seal status before retrying" in detail
    assert f"nova verify --backend sigstore --capsule-id {RUN} <capsule_dir>" in detail
    assert not _bundle(home).exists()
    _wait_for_the_late_bundle(fake, home)


def test_a_capsule_is_not_signed_again_while_its_signing_is_in_flight(
    client: TestClient, fake: _Sigstore, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _time_out_a_signing(client, fake, monkeypatch)
    again = _sign(client)
    assert again.status_code == 409, again.text
    assert "this capsule is still in progress" in again.json()["detail"]
    other = _sign(client, "run-b")
    assert other.status_code == 503
    assert "another Sigstore signing is still running" in other.json()["detail"]
    assert fake.calls.count("detect_credential") == 1
    _wait_for_the_late_bundle(fake, home)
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


def _cache_a_trust_root(named: str | None = None) -> None:
    """What a successful fetch leaves: the root, and fetched metadata naming its digest."""
    metadata, targets = sdk_tuf._get_dirs(sdk_tuf.DEFAULT_TUF_URL)
    digest = named or hashlib.sha256(b"{}").hexdigest()
    listed = {"signed": {"targets": {"trusted_root.json": {"hashes": {"sha256": digest}}}}}
    for path, text in (
        (metadata / "targets.json", json.dumps(listed)),
        (targets / "trusted_root.json", "{}"),
    ):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


@pytest.fixture()
def cached_root(signed: Path) -> None:
    _cache_a_trust_root()


def _verify(client: TestClient) -> Any:
    return client.post(VERIFY_URL, headers=HEADERS, json={"capsule_id": RUN})


def test_verification_runs_off_the_event_loop(
    client: TestClient, fake: _Sigstore, cached_root: Path
) -> None:
    response = _verify(client)
    assert response.status_code == 200, response.text
    assert response.json()["valid"] is True, response.text
    assert fake.on_event_loop is False


def test_the_server_answers_others_while_it_verifies(
    client: TestClient, fake: _Sigstore, cached_root: Path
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
    client: TestClient, fake: _Sigstore, cached_root: Path, monkeypatch: pytest.MonkeyPatch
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


def _assert_not_verified(response: Any) -> None:
    assert response.status_code == 503, response.text
    body = response.json()
    assert "valid" not in body  # not judged, so never "invalid"
    assert "Not verified" in body["detail"]
    assert "cached Sigstore trust root" in body["detail"]
    assert f"nova verify --backend sigstore --capsule-id {RUN} <capsule_dir>" in body["detail"]


def test_a_cached_trust_root_is_used_offline(
    client: TestClient, fake: _Sigstore, cached_root: None
) -> None:
    assert _verify(client).json()["valid"] is True
    assert fake.offline == [True]


def test_without_a_cached_trust_root_it_is_fetched(
    client: TestClient, fake: _Sigstore, signed: Path
) -> None:
    assert _verify(client).json()["valid"] is True
    assert fake.offline == [False, True]  # one fetch, then verified from the cache


def test_no_cached_trust_root_and_no_network_is_503_not_invalid(
    client: TestClient, fake: _Sigstore, signed: Path
) -> None:
    fake.fetch_error = OSError("network is unreachable")
    _assert_not_verified(_verify(client))
    assert fake.offline == [False]


def test_an_unreadable_cached_root_and_no_network_is_503_not_invalid(
    client: TestClient, fake: _Sigstore, cached_root: None
) -> None:
    fake.cache_error = ValueError("broken trusted_root.json")
    _assert_not_verified(_verify(client))
    assert fake.offline == [True]


def test_a_bad_signature_is_still_200_invalid(
    client: TestClient, fake: _Sigstore, cached_root: None
) -> None:
    fake.signature_error = ValueError("signature does not match")
    response = _verify(client)
    assert response.status_code == 200, response.text
    assert response.json()["valid"] is False


def test_the_copy_shipped_with_sigstore_is_not_a_cached_root(home: Path) -> None:
    """Sigstore's real offline loader writes it into the cache; nothing is fetched."""
    updater = sdk_tuf.TrustUpdater(sdk_tuf.DEFAULT_TUF_URL, offline=True)
    assert Path(updater.get_trusted_root_path()).is_file()
    assert sigstore_signer.has_cached_trust_root() is False
    _cache_a_trust_root(named="0" * 64)  # a fetch that got the metadata, not the root
    assert sigstore_signer.has_cached_trust_root() is False
    _cache_a_trust_root()
    assert sigstore_signer.has_cached_trust_root() is True


def test_concurrent_verifications_share_one_fetch(
    client: TestClient, fake: _Sigstore, signed: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    looked: list[bool] = []
    real = sigstore_signer.has_cached_trust_root

    def look() -> bool:
        looked.append(real())
        return looked[-1]

    monkeypatch.setattr(sigstore_signer, "has_cached_trust_root", look)
    fake.fetch_release.clear()
    answers: list[Any] = []
    requests = [threading.Thread(target=lambda: answers.append(_verify(client))) for _ in "abc"]
    for request in requests:
        request.start()
    for _ in range(250):  # until all three found the cache empty
        if len(looked) == 3:
            break
        threading.Event().wait(0.02)
    fake.fetch_release.set()
    for request in requests:
        request.join(timeout=10)
    assert looked[:3] == [False, False, False]
    assert [answer.status_code for answer in answers] == [200, 200, 200]
    assert fake.offline.count(False) == 1


def test_a_hung_fetch_times_out_and_no_second_one_is_started(
    client: TestClient, fake: _Sigstore, signed: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(serve_app, "SIGSTORE_VERIFY_TIMEOUT_S", 0.2)
    fake.fetch_release.clear()
    first, second = _verify(client), _verify(client)
    assert (first.status_code, second.status_code) == (504, 504), second.text
    assert "valid" not in second.json()
    assert fake.offline == [False]
    fake.fetch_release.set()
    assert fake.fetch_done.wait(timeout=5)  # its write must land in this test's home


def test_an_air_gapped_server_fetches_nothing(
    client: TestClient, fake: _Sigstore, signed: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "air_gapped")
    response = _verify(client)
    assert response.status_code == 503, response.text
    detail = response.json()["detail"]
    assert "not judged" in detail and "NOVA_CAPTURE_LEVEL=air_gapped" in detail
    assert fake.offline == []
    _cache_a_trust_root()  # a root brought in by other means is still used
    assert _verify(client).json()["valid"] is True
    assert fake.offline == [True]


def test_the_fetch_is_logged_once_with_the_host(
    client: TestClient, fake: _Sigstore, signed: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger=sigstore_signer.__name__):
        assert _verify(client).status_code == 200
        assert _verify(client).status_code == 200
    lines = [r for r in caplog.records if "tuf-repo-cdn.sigstore.dev" in r.getMessage()]
    assert [r.levelno for r in lines] == [logging.WARNING]


def test_without_the_sdk_cache_helper_nothing_is_judged_or_fetched(
    client: TestClient, fake: _Sigstore, signed: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delattr(sdk_tuf, "_get_dirs")
    _assert_not_verified(_verify(client))
    assert fake.offline == []


def test_the_command_line_verifier_refreshes_the_trust_root_first(
    fake: _Sigstore, home: Path
) -> None:
    _cache_a_trust_root()
    result = SigstoreSigner().verify_bundle({}, b"manifest")
    assert (result.valid, result.trust_root_cached) == (True, False)
    assert fake.offline == [False]


def _nova_verify(tmp_path: Path) -> Any:
    return CliRunner().invoke(
        cli, ["verify", "--backend", "sigstore", "--capsule-id", RUN, str(tmp_path / "runs" / RUN)]
    )


def test_nova_verify_without_a_trust_root_is_not_checked_and_exits_3(
    fake: _Sigstore, signed: Path, tmp_path: Path
) -> None:
    fake.fetch_error = OSError("network is unreachable")
    result = _nova_verify(tmp_path)
    assert result.exit_code == 3, result.output
    assert "NOT CHECKED" in result.output
    assert "not judged" in result.output
    assert "valid=False" not in result.output


def test_nova_verify_without_network_uses_the_cached_root_and_says_so(
    fake: _Sigstore, cached_root: None, tmp_path: Path
) -> None:
    fake.fetch_error = OSError("network is unreachable")
    result = _nova_verify(tmp_path)
    assert result.exit_code == 0, result.output
    assert "cached trust root" in result.output
    assert fake.offline == [False, True]


def test_nova_verify_reports_a_bad_signature_as_exit_1(
    fake: _Sigstore, signed: Path, tmp_path: Path
) -> None:
    fake.signature_error = ValueError("signature does not match")
    result = _nova_verify(tmp_path)
    assert result.exit_code == 1, result.output
    assert "NOT CHECKED" not in result.output


# ── NOVA_CAPTURE_LEVEL=air_gapped: no path connects to Sigstore or Rekor ─────

AIR = "NOVA_CAPTURE_LEVEL=air_gapped"


@pytest.fixture()
def air_gapped(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "air_gapped")


def _flat(text: str) -> str:
    return " ".join(text.split())


@pytest.mark.parametrize("interactive", [True, False])
def test_an_air_gapped_signer_asks_nothing(
    fake: _Sigstore, air_gapped: None, interactive: bool
) -> None:
    fake.token = "ambient-token"
    with pytest.raises(sigstore_signer.AirGappedError, match=AIR):
        SigstoreSigner().sign_artifact(b"manifest", interactive=interactive)
    assert fake.calls == []  # not even the ambient credential, which is itself a request


def test_the_air_gapped_sign_route_refuses(
    client: TestClient, fake: _Sigstore, air_gapped: None, home: Path
) -> None:
    fake.token = "ambient-token"
    response = _sign(client)
    assert response.status_code == 503, response.text
    assert "Not signed" in response.json()["detail"] and AIR in response.json()["detail"]
    assert fake.calls == []
    assert not list(home.rglob("*.bundle.json"))


def test_nova_seal_sign_refuses_when_air_gapped(
    fake: _Sigstore, air_gapped: None, home: Path, tmp_path: Path
) -> None:
    fake.token = "ambient-token"
    manifest = tmp_path / "runs" / RUN / "capsule.yaml"
    result = CliRunner().invoke(
        cli, ["seal", "sign", str(manifest), "--backend", "sigstore", "--home", str(home)]
    )
    assert result.exit_code == 1, result.output
    assert "Not signed" in _flat(result.output) and AIR in _flat(result.output)
    assert "OIDC" not in result.output
    assert fake.calls == []
    assert not list(home.rglob("*.bundle.json"))


def test_an_air_gapped_verifier_fetches_no_trust_root(
    fake: _Sigstore, air_gapped: None
) -> None:
    with pytest.raises(sigstore_signer.TrustRootUnavailableError, match=AIR):
        SigstoreSigner().verify_bundle({}, b"manifest")
    with pytest.raises(sigstore_signer.TrustRootUnavailableError, match=AIR):
        sigstore_signer.fetch_trust_root()
    assert fake.offline == []


def test_air_gapped_nova_verify_without_a_cached_root_is_not_verified(
    fake: _Sigstore, signed: Path, air_gapped: None, tmp_path: Path
) -> None:
    result = _nova_verify(tmp_path)
    assert result.exit_code == 3, result.output
    assert "not verified" in _flat(result.output) and AIR in _flat(result.output)
    assert "network access" not in _flat(result.output)
    assert fake.offline == []


def test_air_gapped_nova_verify_uses_the_cached_root(
    fake: _Sigstore, signed: Path, air_gapped: None, tmp_path: Path
) -> None:
    _cache_a_trust_root()
    result = _nova_verify(tmp_path)
    assert result.exit_code == 0, result.output
    assert "cached trust root" in _flat(result.output)
    assert fake.offline == [True]


def _publish(monkeypatch: pytest.MonkeyPatch, url: str | None) -> list[dict[str, Any]]:
    """Publish once with NOVA_REKOR_URL=*url*; what would have been sent."""
    posted: list[dict[str, Any]] = []
    monkeypatch.setattr(httpx, "post", lambda to, **kw: posted.append({"to": to, **kw}))
    if url is None:
        monkeypatch.delenv("NOVA_REKOR_URL", raising=False)
    else:
        monkeypatch.setenv("NOVA_REKOR_URL", url)
    rekor_client.maybe_publish(b'{"payload": "", "signatures": []}')
    return posted


@pytest.mark.parametrize(
    "url",
    [
        "https://rekor.internal",
        "https://REKOR.Corp.Example.:8443/base/",
        "http://10.0.0.5:3000",
        "http://[::1]:3000",
        "http://localhost:3000",
        "https://rekor.sigstore.dev@rekor.internal",  # userinfo: the host is internal
        "https://notsigstore.dev",
        "https://sigstore.dev.internal",
    ],
)
def test_air_gapped_publishes_to_a_named_private_rekor(
    air_gapped: None, monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    posted = _publish(monkeypatch, url)
    assert len(posted) == 1, url
    assert posted[0]["to"].endswith("/api/v1/log/entries")
    assert not posted[0].get("follow_redirects")  # a redirect could leave the network


@pytest.mark.parametrize(
    "url",
    [
        "https://rekor.sigstore.dev",
        "HTTPS://Rekor.SigStore.DEV",
        "https://rekor.sigstore.dev.",
        "https://rekor.sigstore.dev..",
        "https://rekor.sigstore.dev:443/",
        "https://user:secret@rekor.sigstore.dev",
        "https://rekor.internal@rekor.sigstore.dev",
        "https://sigstore.dev",
        "https://log2025-1.rekor.sigstore.dev",
        "https://rekor.sigstage.dev",
        "https://rekor\u3002sigstore\u3002dev",  # an ideographic full stop is a dot
        "https://\uff52ekor.sigstore.dev",  # a full-width r
        "https://rekor%2esigstore.dev",
        "https://rekor.internal\\@rekor.sigstore.dev",
        "https://rekor.sigstore.dev\\@rekor.internal",
        "https://rekor.internal:99999",
        "https://rekor.internal:port",
        "https://rek or.internal",
        "https://",
        "https:///rekor.internal",
        "rekor.internal",
        "ftp://rekor.internal",
    ],
)
def test_air_gapped_refuses_a_public_or_unclear_rekor_url(
    air_gapped: None,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    url: str,
) -> None:
    with caplog.at_level(logging.WARNING, logger=rekor_client.__name__):
        assert _publish(monkeypatch, url) == [], url
    assert AIR in caplog.text
    assert "secret" not in caplog.text


def test_air_gapped_with_no_rekor_url_sends_nothing(
    air_gapped: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _publish(monkeypatch, None) == []


def test_the_public_rekor_stays_usable_when_not_air_gapped(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert len(_publish(monkeypatch, "https://rekor.sigstore.dev")) == 1
