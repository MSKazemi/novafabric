"""Fixtures of ``tests/promote``, ``tests/client`` and ``tests/events``.

``tests/conftest.py`` imports them. Not in the directory's own ``conftest.py``: pytest
binds a conftest's fixtures to the first node it builds for that directory. Naming a
file of ``tests/`` between two files of the directory builds a second node, whose tests
would get none of them. An autouse fixture here limits itself to its directory.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

_TESTS = Path(__file__).parent


# -- tests/promote ---------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _self_signed_promote_fixtures(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
    # Strips NOVAFABRIC_* variables, so it has to run before this one sets one.
    _hermetic_novafabric_env: None,
) -> None:
    """Promote tests sign with self-signed fixture certificates and exercise SoD logic,
    not signer identity, so they opt in to ADR-0315's explicit insecure mode. Trust-root
    enforcement is pinned in tests/seal/test_promote_trust_root.py."""
    if not request.path.is_relative_to(_TESTS / "promote"):
        return
    monkeypatch.setenv("NOVAFABRIC_PROMOTE_INSECURE_SELF_SIGNED", "1")


FIXTURE_KEYS = _TESTS / "fixtures" / "promote" / "keys"


@pytest.fixture
def proposer_key_path() -> Path:
    return FIXTURE_KEYS / "proposer.pem"


@pytest.fixture
def proposer_cert_path() -> Path:
    return FIXTURE_KEYS / "proposer_cert.pem"


@pytest.fixture
def approver_key_path() -> Path:
    return FIXTURE_KEYS / "approver.pem"


@pytest.fixture
def approver_cert_path() -> Path:
    return FIXTURE_KEYS / "approver_cert.pem"


@pytest.fixture
def admin_key_path() -> Path:
    return FIXTURE_KEYS / "admin.pem"


@pytest.fixture
def admin_cert_path() -> Path:
    return FIXTURE_KEYS / "admin_cert.pem"


@pytest.fixture
def proposer_subject() -> str:
    return "proposer"  # CN from certificate


@pytest.fixture
def approver_subject() -> str:
    return "approver"


@pytest.fixture
def local_policy_store(tmp_path: Path):  # type: ignore[no-untyped-def]
    from novafabric.promote.policy_store import PolicyStore

    return PolicyStore(tmp_path / "test_merkle.db")


@pytest.fixture
def local_bundle_store(tmp_path: Path):  # type: ignore[no-untyped-def]
    from novafabric.promote.bundle_store import PromoteBundleStore

    return PromoteBundleStore(tmp_path)


# -- tests/client ----------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _fresh_deprecation_registry(request: pytest.FixtureRequest) -> Iterator[None]:
    """The warn-once registry is process-wide; keep client tests independent."""
    if not request.path.is_relative_to(_TESTS / "client"):
        yield
        return
    from novafabric.client import reset_deprecation_warnings

    reset_deprecation_warnings()
    yield
    reset_deprecation_warnings()


@pytest.fixture
def no_sleep(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Replace the retry sleep with a recorder; returns the recorded delays."""
    delays: list[float] = []
    monkeypatch.setattr("novafabric.client._client._sleep", delays.append)
    return delays


# -- tests/events ----------------------------------------------------------------------

_EVENT_ENV_VARS = [
    "NOVA_EVENTS_LOG",
    "NOVA_EVENTS_WEBHOOK",
    "NOVA_EVENTS_COMMAND",
    "NOVA_EVENTS_MAX_RETRIES",
    "NOVA_EVENTS_TIMEOUT_S",
    "NOVA_EVENTS_SIGN_SECRET",
    "NOVA_EVENTS_SIGN_KEYID",
    # ADR-0192 operational alerts — same opt-in discipline.
    "NOVA_ALERTS_WEBHOOK",
    "NOVA_ALERTS_MIN_SEVERITY",
    "NOVA_ALERTS_TYPES",
    "NOVA_ALERTS_DEDUP_WINDOW_S",
    "NOVA_ALERTS_DEDUP_MAX_ENTRIES",
    "NOVA_ALERTS_MAX_RETRIES",
    "NOVA_ALERTS_TIMEOUT_S",
    "NOVA_ALERTS_SIGN_SECRET",
    "NOVA_ALERTS_SIGN_KEYID",
    "NOVA_ALERTS_AUDIT_LOG",
]


@pytest.fixture(autouse=True)
def _clean_events_env(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every events test starts unconfigured — the opt-in default."""
    if not request.path.is_relative_to(_TESTS / "events"):
        return
    for var in _EVENT_ENV_VARS:
        monkeypatch.delenv(var, raising=False)


@dataclass
class RecordingWebhook:
    url: str
    server: ThreadingHTTPServer
    received: list[dict[str, Any]] = field(default_factory=list)


@pytest.fixture
def webhook_server() -> Iterator[RecordingWebhook]:
    """Local test HTTP server recording every POST it receives."""
    received: list[dict[str, Any]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 — http.server API
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length)
            received.append({"body": body, "headers": dict(self.headers)})
            code = getattr(self.server, "response_code", 200)
            self.send_response(code)
            self.end_headers()

        def log_message(self, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    hook = RecordingWebhook(
        url=f"http://127.0.0.1:{server.server_port}/nova-hook",
        server=server,
        received=received,
    )
    yield hook
    server.shutdown()
    server.server_close()
