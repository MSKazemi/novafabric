"""A full disk under the dashboard actions that must not be repeated.

``policy/sign`` stores a new policy version, a ratchet rotation erases the previous
chain key and ``sigstore/sign`` adds a public transparency-log entry. A volume that is
full before the call leaves all three undone (503). One that fills after the action
gets the action's own answer with ``audit_recorded: false``, never a bare 500 that
would have the caller do it again. A refused call keeps its 4xx.

Nothing here contacts Sigstore: its signer is a fake.
"""

from __future__ import annotations

import errno
import os
from pathlib import Path
from typing import Any, NamedTuple

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.audit import _room  # noqa: E402
from novafabric.promote.policy_store import PolicyStore  # noqa: E402
from novafabric.serve import audit  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402
from novafabric.trust.novaseal.ratchet import load_state  # noqa: E402
from novafabric.trust.novaseal.sigstore_signer import SigstoreSigner  # noqa: E402

TOKEN = "disk-full-token-0123456789abcdef"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}
UNWRITABLE = "the dashboard audit log cannot be written, so nothing was done"
KEYS = Path(__file__).parent.parent / "fixtures" / "promote" / "keys"
NODE = "node-a"
RUN = "run-a"


class Action(NamedTuple):
    url: str
    body: dict[str, Any]
    #: A body the route refuses, and the status it refuses it with.
    refused: dict[str, Any]
    status: int


def _actions(home: Path) -> dict[str, Action]:
    policy = {
        "key_path": str(KEYS / "admin.pem"),
        "cert_path": str(KEYS / "admin_cert.pem"),
        "proposer_subjects": ["alice"],
        "approver_subjects": ["bob"],
        "db_path": str(home / "policy.db"),
    }
    return {
        "policy_sign": Action(
            "/api/policy/sign", policy, {**policy, "proposer_subjects": []}, 400
        ),
        "ratchet_rotate": Action(
            "/api/seal/ratchet/rotate",
            {"node_id": NODE, "confirmed": True},
            {"node_id": NODE},
            400,
        ),
        "sigstore_sign": Action(
            "/api/seal/sigstore/sign", {"capsule_id": RUN}, {"capsule_id": "no-such-run"}, 404
        ),
    }


NAMES = ["policy_sign", "ratchet_rotate", "sigstore_sign"]


@pytest.fixture()
def signed(monkeypatch: pytest.MonkeyPatch) -> list[bytes]:
    """What was sent to the public transparency log."""
    sent: list[bytes] = []

    def sign_artifact(self: Any, artifact: bytes, **kwargs: Any) -> dict[str, Any]:
        sent.append(artifact)
        return {"verificationMaterial": {"tlogEntries": [{"logIndex": "7"}]}}

    monkeypatch.setattr(SigstoreSigner, "sign_artifact", sign_artifact)
    return sent


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(tmp_path / "audit.jsonl"))
    monkeypatch.delenv("NOVAFABRIC_RATCHET_DIR", raising=False)
    monkeypatch.setenv("NOVAFABRIC_SERVE_PATH_ROOTS", os.pathsep.join([str(KEYS), str(tmp_path)]))
    cap = tmp_path / "runs" / RUN
    cap.mkdir(parents=True)
    (cap / "capsule.yaml").write_text(f"run_id: {RUN}\n")
    return tmp_path


@pytest.fixture()
def client(home: Path) -> TestClient:
    app = create_app(token=TOKEN, capsule_dir=home / "runs", db_path=home / "r.db", static_dir=None)
    client = TestClient(app, raise_server_exceptions=False)
    ready = client.post("/api/seal/ratchet/init", headers=HEADERS, json={"node_id": NODE})
    assert ready.json()["ok"], ready.text
    return client


def _no_space() -> OSError:
    return OSError(errno.ENOSPC, "No space left on device")


def _full_before(monkeypatch: pytest.MonkeyPatch) -> None:
    """The volume takes nothing more: no room for a record can be claimed."""

    def write_all(*args: Any) -> None:
        raise _no_space()

    monkeypatch.setattr(_room, "_write_all", write_all)


def _fills_after(monkeypatch: pytest.MonkeyPatch) -> None:
    """The room was there, and the volume is full when the record is appended."""

    def append_line(*args: Any, **kwargs: Any) -> None:
        raise _no_space()

    monkeypatch.setattr(audit, "append_line", append_line)


def _done(name: str, home: Path, signed: list[bytes]) -> int:
    """How often the action has happened."""
    if name == "ratchet_rotate":
        return load_state(NODE).epoch
    if name == "sigstore_sign":
        return len(signed)
    if not (home / "policy.db").exists():
        return 0
    store = PolicyStore(home / "policy.db", read_only=True)
    try:
        return len(store.list_all())
    finally:
        store.close()


@pytest.mark.parametrize("name", NAMES)
def test_a_full_volume_leaves_the_action_undone(
    client: TestClient,
    home: Path,
    signed: list[bytes],
    monkeypatch: pytest.MonkeyPatch,
    name: str,
) -> None:
    action = _actions(home)[name]
    _full_before(monkeypatch)

    answer = client.post(action.url, headers=HEADERS, json=action.body)

    assert (answer.status_code, answer.json()["detail"]) == (503, UNWRITABLE), answer.text
    assert _done(name, home, signed) == 0


@pytest.mark.parametrize("name", NAMES)
def test_a_volume_that_fills_during_the_action_answers_with_its_result(
    client: TestClient,
    home: Path,
    signed: list[bytes],
    monkeypatch: pytest.MonkeyPatch,
    name: str,
) -> None:
    action = _actions(home)[name]
    _fills_after(monkeypatch)

    answer = client.post(action.url, headers=HEADERS, json=action.body)

    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert (body["ok"], body["audit_recorded"]) == (True, False), body
    assert _done(name, home, signed) == 1


@pytest.mark.parametrize("full", [_full_before, _fills_after], ids=["before", "during"])
@pytest.mark.parametrize("name", NAMES)
def test_a_refused_call_on_a_full_volume_is_not_a_500(
    client: TestClient,
    home: Path,
    signed: list[bytes],
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    full: Any,
) -> None:
    action = _actions(home)[name]
    full(monkeypatch)

    answer = client.post(action.url, headers=HEADERS, json=action.refused)

    # An unconfirmed rotation attempts nothing, so it needs no room for a record.
    unconfirmed = name == "ratchet_rotate"
    expected = action.status if full is _fills_after or unconfirmed else 503
    assert answer.status_code == expected, answer.text
    assert _done(name, home, signed) == 0
