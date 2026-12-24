"""The ``/v0`` capsule answers say which capsules carry a seal that does not verify."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from _sealed_capsule import seal_home  # noqa: E402
from assurance_challenge import corpus  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from novafabric.server import deps  # noqa: E402
from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.config import ServerConfig  # noqa: E402
from novafabric.server.pagination import encode_cursor  # noqa: E402

KEYSET: dict[str, Any] = {}
OFFSET: dict[str, Any] = {"cursor": encode_cursor(0)}


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    seal_home(tmp_path / "home", monkeypatch)
    path = tmp_path / "capsules"
    path.mkdir()
    return path


@pytest.fixture
def client(tmp_path: Path, store: Path) -> TestClient:
    app = create_app(ServerConfig(db_path=str(tmp_path / "registry.db"), insecure_no_auth=True))
    app.dependency_overrides[deps.get_capsule_dir] = lambda: store
    return TestClient(app)


def _capsule(store: Path, directory: str, run_id: str) -> Path:
    """A sealed capsule, stored under *directory* with the manifest naming *run_id*."""
    capsule = store / directory
    fields = corpus.manifest()
    fields["run_id"] = run_id
    corpus.seal(capsule, corpus.write(capsule, corpus.files(), fields))
    return capsule


def _tamper(capsule: Path) -> None:
    (capsule / "outputs" / "stdout.txt").write_text("edited after sealing\n")


def _items(client: TestClient, params: dict[str, Any]) -> dict[str, dict[str, Any]]:
    response = client.get("/v0/capsules", params=params)
    assert response.status_code == 200, response.text
    return {item["run_id"]: item for item in response.json()["items"]}


@pytest.mark.parametrize("params", [KEYSET, OFFSET], ids=["keyset", "offset"])
def test_the_list_flags_only_the_capsule_whose_seal_is_invalid(
    client: TestClient, store: Path, params: dict[str, Any]
) -> None:
    _capsule(store, "run-ok", "run-ok")
    _tamper(_capsule(store, "run-bad", "run-bad"))
    (store / "run-plain").mkdir()
    (store / "run-plain" / "capsule.yaml").write_text("run_id: run-plain\n")

    items = _items(client, params)

    assert items["run-bad"]["seal_invalid"] is True
    assert "seal_invalid" not in items["run-ok"]
    assert "seal_invalid" not in items["run-plain"]
    assert not any("capsule_path" in item for item in items.values())


@pytest.mark.parametrize("params", [KEYSET, OFFSET], ids=["keyset", "offset"])
def test_a_capsule_stored_under_another_name_is_still_checked(
    client: TestClient, store: Path, params: dict[str, Any]
) -> None:
    _tamper(_capsule(store, "copied-in", "run-bad"))

    assert _items(client, params)["run-bad"]["seal_invalid"] is True


def test_a_capsule_edited_after_it_was_listed_is_flagged_next_time(
    client: TestClient, store: Path
) -> None:
    capsule = _capsule(store, "run-a", "run-a")
    assert "seal_invalid" not in _items(client, KEYSET)["run-a"]

    _tamper(capsule)

    assert _items(client, KEYSET)["run-a"]["seal_invalid"] is True


def test_only_the_returned_page_is_verified(
    client: TestClient, store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("run-a", "run-b", "run-c"):
        _capsule(store, name, name)
    from novafabric.serve import seal_listing

    checked: list[str] = []
    real = seal_listing.seal_verdict_for_reading

    def _spy(capsule_dir: Path, **kwargs: Any) -> Any:
        checked.append(capsule_dir.name)
        return real(capsule_dir, **kwargs)

    monkeypatch.setattr(seal_listing, "seal_verdict_for_reading", _spy)

    assert len(_items(client, {"limit": 1})) == 1

    assert len(checked) == 1


def _upload(client: TestClient, capsule: Path) -> dict[str, Any]:
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as zf:
        for path in sorted(capsule.rglob("*")):
            if path.is_file():
                zf.write(path, path.relative_to(capsule).as_posix())
    response = client.post(
        "/v0/capsules",
        files={"capsule": ("capsule.zip", archive.getvalue(), "application/zip")},
    )
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


@pytest.mark.parametrize("edited", [True, False], ids=["edited", "intact"])
def test_upload_and_detail_say_when_the_seal_is_invalid(
    client: TestClient, store: Path, tmp_path: Path, edited: bool
) -> None:
    capsule = _capsule(tmp_path / "elsewhere", "run-up", "run-up")
    if edited:
        _tamper(capsule)

    uploaded = _upload(client, capsule)  # stored either way: the evidence is kept
    detail = client.get("/v0/capsules/run-up").json()

    assert uploaded.get("seal_invalid") is (True if edited else None)
    assert detail.get("seal_invalid") is (True if edited else None)
    assert (store / "run-up" / ".seal").is_dir()


@pytest.mark.parametrize("edited", [True, False], ids=["edited", "intact"])
def test_the_detail_findings_are_declared_in_the_contract(
    client: TestClient, store: Path, edited: bool
) -> None:
    capsule = _capsule(store, "run-a", "run-a")
    if edited:
        _tamper(capsule)

    schemas = client.app.openapi()["components"]["schemas"]  # type: ignore[attr-defined]
    findings = client.get("/v0/capsules/run-a").json().get("findings")

    assert "findings" in schemas["CapsuleDetail"]["properties"]
    declared = set(schemas["CapsuleFinding"]["properties"])
    if edited:
        assert [set(finding) for finding in findings] == [declared]
    else:
        assert findings is None
