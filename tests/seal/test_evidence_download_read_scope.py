"""A signed Evidence Bundle is downloaded whole, so below ``admin`` it may be refused.

A bundle that holds a file hidden by its name (``.seal/`` aside) or the recorded
reason why its capsule was left unsealed is not handed to a caller who may not read
those in the capsule. It is never altered: its digests cover every member.
"""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient

from novafabric import _paths as _nf_paths
from novafabric.evidence.bundle import CapsuleSetBundleBuilder
from novafabric.evidence.signing import LocalSigner, ensure_signing_key
from novafabric.serve import token_store
from novafabric.serve.app import create_app

from .test_uncovered_evidence import _captured, _isolated, _seal  # noqa: F401

SECRET = "cannot open /srv/elsewhere/key-material"
PLANTED = "planted-hidden-content"
SERVER_TOKEN = "server-token-0123456789abcdef"
LOCAL = {"host": "127.0.0.1:4321"}
BELOW_ADMIN = ("read", "operate", "audit")


@pytest.fixture(autouse=True)
def _evidence_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVAFABRIC_EVIDENCE_DIR", str(tmp_path / "evidence"))


def _capsule(tmp_path: Path, *, reason: bool = False, hidden: tuple[str, ...] = ()) -> Path:
    capsule = _captured(tmp_path)
    if reason:
        manifest = yaml.safe_load((capsule / "capsule.yaml").read_text())
        manifest.setdefault("metadata", {})["finalization_error"] = SECRET
        (capsule / "capsule.yaml").write_text(yaml.safe_dump(manifest))
    _plant(capsule, hidden)
    return capsule


def _plant(capsule: Path, names: tuple[str, ...]) -> None:
    for name in names:
        (capsule / name).parent.mkdir(parents=True, exist_ok=True)
        (capsule / name).write_text(PLANTED)


def _client(tmp_path: Path) -> TestClient:
    return TestClient(create_app(capsule_dir=tmp_path / "runs", token=SERVER_TOKEN))


def _headers(scope: str) -> dict[str, str]:
    token = SERVER_TOKEN
    if scope != "server":
        token = f"issued-{scope}-" + "c" * 32
        if not token_store.find_active(token):
            token_store.issue(scope, token, scope=scope)
    return {**LOCAL, "authorization": f"Bearer {token}"}


def _build(client: TestClient, capsule: Path) -> str:
    """An ``operate`` token exports the capsule, as in the normal flow."""
    response = client.post(
        f"/api/evidence/{capsule.name}", headers=_headers("operate"), json={"confirmed": True}
    )
    assert response.status_code == 200, response.text
    assert _stored(capsule.name).is_file()
    return capsule.name


def _stored(bundle_id: str) -> Path:
    return _nf_paths.evidence_dir() / f"{bundle_id}.zip"


def _download(client: TestClient, bundle_id: str, scope: str) -> Any:
    return client.get(f"/api/evidence/{bundle_id}/download", headers=_headers(scope))


def _mint(client: TestClient, bundle_id: str, scope: str) -> Any:
    return client.post(f"/api/evidence/{bundle_id}/download-ticket", headers=_headers(scope))


def _assert_refused(response: Any) -> None:
    assert response.status_code == 403, response.status_code
    detail = response.json()["detail"]
    assert "admin" in detail
    for withheld in (SECRET, PLANTED, ".env", "/srv/", str(_nf_paths.evidence_dir())):
        assert withheld not in detail


def _assert_whole(response: Any, bundle_id: str) -> None:
    assert response.status_code == 200, response.text[:300]
    assert response.content == _stored(bundle_id).read_bytes()


def _zip_holds(bundle_id: str, needle: str) -> bool:
    with zipfile.ZipFile(_stored(bundle_id)) as zf:
        return any(needle.encode() in zf.read(name) for name in zf.namelist())


WITHHELD = [
    pytest.param({"reason": True}, id="recorded-reason"),
    pytest.param({"hidden": (".env",)}, id="hidden-file"),
    pytest.param({"hidden": ("outputs/.cache/x.txt",)}, id="hidden-folder"),
]


@pytest.mark.parametrize("scope", BELOW_ADMIN)
@pytest.mark.parametrize("planted", WITHHELD)
def test_below_admin_the_download_and_its_ticket_are_refused(
    tmp_path: Path, planted: dict[str, Any], scope: str
) -> None:
    capsule = _capsule(tmp_path, **planted)
    client = _client(tmp_path)
    bundle_id = _build(client, capsule)
    # The bundle really carries it: refusing is what keeps it from the caller.
    assert _zip_holds(bundle_id, SECRET if planted.get("reason") else PLANTED)
    before = _stored(bundle_id).read_bytes()

    _assert_refused(_download(client, bundle_id, scope))
    _assert_refused(_mint(client, bundle_id, scope))
    assert _stored(bundle_id).read_bytes() == before


@pytest.mark.parametrize("planted", WITHHELD)
@pytest.mark.parametrize("sealed", [False, True], ids=["unsealed", "sealed"])
def test_admin_downloads_it_as_before(
    tmp_path: Path, planted: dict[str, Any], sealed: bool
) -> None:
    capsule = _capsule(tmp_path, **planted)
    if sealed:
        _seal(capsule, tmp_path)
    client = _client(tmp_path)
    bundle_id = _build(client, capsule)

    for scope in ("server", "admin"):
        _assert_whole(_download(client, bundle_id, scope), bundle_id)
        minted = _mint(client, bundle_id, scope)
        assert minted.status_code == 200, minted.text
        _assert_whole(client.get(minted.json()["download_url"], headers=LOCAL), bundle_id)


@pytest.mark.parametrize("planted", WITHHELD)
def test_a_sealed_capsule_is_refused_too(tmp_path: Path, planted: dict[str, Any]) -> None:
    capsule = _capsule(tmp_path, **planted)
    _seal(capsule, tmp_path)
    client = _client(tmp_path)
    bundle_id = _build(client, capsule)

    _assert_refused(_download(client, bundle_id, "read"))


@pytest.mark.parametrize("sealed", [False, True], ids=["unsealed", "sealed"])
def test_an_ordinary_bundle_downloads_below_admin(tmp_path: Path, sealed: bool) -> None:
    capsule = _capsule(tmp_path)
    if sealed:
        _seal(capsule, tmp_path)
    client = _client(tmp_path)
    bundle_id = _build(client, capsule)

    for scope in BELOW_ADMIN:
        _assert_whole(_download(client, bundle_id, scope), bundle_id)
        minted = _mint(client, bundle_id, scope)
        assert minted.status_code == 200, minted.text
        _assert_whole(client.get(minted.json()["download_url"], headers=LOCAL), bundle_id)


def test_a_hidden_file_the_bundle_does_not_carry_refuses_nothing(tmp_path: Path) -> None:
    """Added after sealing: listed by name and digest, its content is not in the bundle."""
    capsule = _capsule(tmp_path)
    _seal(capsule, tmp_path)
    _plant(capsule, (".env",))
    client = _client(tmp_path)
    bundle_id = _build(client, capsule)
    assert not _zip_holds(bundle_id, PLANTED)

    _assert_whole(_download(client, bundle_id, "read"), bundle_id)


def test_a_ticket_does_not_open_a_bundle_replaced_after_it_was_minted(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path)
    client = _client(tmp_path)
    bundle_id = _build(client, capsule)
    minted = _mint(client, bundle_id, "read")
    assert minted.status_code == 200, minted.text
    _plant(capsule, (".env",))
    _build(client, capsule)

    _assert_refused(client.get(minted.json()["download_url"], headers=LOCAL))


@pytest.mark.parametrize("sealed", [False, True], ids=["unsealed", "sealed"])
@pytest.mark.parametrize("hidden", [(), (".env",)], ids=["ordinary", "hidden-file"])
def test_a_set_bundle_is_judged_capsule_by_capsule(
    tmp_path: Path, sealed: bool, hidden: tuple[str, ...]
) -> None:
    """``run-capsule/<run_id>/.seal/`` is a seal folder, not a hidden one."""
    first, second = _capsule(tmp_path), _capsule(tmp_path, hidden=hidden)
    if sealed:
        for number, capsule in enumerate((first, second)):
            keys = tmp_path / f"pki{number}"
            keys.mkdir()
            _seal(capsule, keys)
    _nf_paths.evidence_dir().mkdir(parents=True, exist_ok=True)
    ensure_signing_key(tmp_path / "set-key.pem")
    CapsuleSetBundleBuilder(
        [first, second], LocalSigner(tmp_path / "set-key.pem"), _stored("set")
    ).build()
    client = _client(tmp_path)

    response = _download(client, "set", "read")

    if hidden:
        _assert_refused(response)
    else:
        _assert_whole(response, "set")


def _write_zip(bundle_id: str, members: dict[str, str]) -> None:
    _nf_paths.evidence_dir().mkdir(parents=True, exist_ok=True)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        for name, text in members.items():
            zf.writestr(name, text)
    _stored(bundle_id).write_bytes(buffer.getvalue())


_PLAIN = {"manifest.json": "{}", "run-capsule/capsule.yaml": "run_id: a\n"}


@pytest.mark.parametrize(
    "extra",
    [
        pytest.param({"derived/.notes": PLANTED}, id="hidden-under-derived"),
        pytest.param({"run-capsule/.seal/.env": PLANTED}, id="hidden-inside-seal"),
        pytest.param({"run-capsule/outputs/.seal/x": PLANTED}, id="seal-folder-not-at-root"),
        pytest.param(
            {"run-capsule/capsule.yaml": f'metadata: {{"finalization_error": "{SECRET}"}}\n'},
            id="reason-in-another-layout",
        ),
        pytest.param(
            {"run-capsule/capsule.yaml": f"metadata:\n  finalization_error: {SECRET}\n  x: ["},
            id="damaged-manifest-with-reason",
        ),
    ],
)
def test_other_shapes_of_the_same_content(tmp_path: Path, extra: dict[str, str]) -> None:
    _write_zip("made", {**_PLAIN, **extra})
    client = _client(tmp_path)

    _assert_refused(_download(client, "made", "read"))
    _assert_whole(_download(client, "made", "server"), "made")


def test_below_admin_what_cannot_be_looked_into_is_refused(tmp_path: Path) -> None:
    _nf_paths.evidence_dir().mkdir(parents=True, exist_ok=True)
    _stored("broken").write_bytes(json.dumps({"not": "a zip"}).encode())
    client = _client(tmp_path)

    refused = _download(client, "broken", "read")
    assert refused.status_code == 403
    assert "admin" in refused.json()["detail"]
    _assert_whole(_download(client, "broken", "server"), "broken")
