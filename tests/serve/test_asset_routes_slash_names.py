"""An asset whose name holds ``/`` is served by every route that takes the name in the path."""
from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from novafabric._route_params import plain_template
from novafabric.registry.service import get_asset, list_assets, register_asset
from novafabric.serve.app import create_app
from novafabric.spec.validator import validate_spec

TOKEN = "t" * 32
H = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    path = tmp_path / "registry.db"
    monkeypatch.setenv("NOVAFABRIC_DB_PATH", str(path))
    return path


@pytest.fixture
def client(db: Path, tmp_path: Path) -> Iterator[TestClient]:
    app = create_app(
        capsule_dir=tmp_path / "runs", token=TOKEN, db_path=db, static_dir=None
    )
    with TestClient(app, base_url="http://127.0.0.1") as c:
        yield c


def _register(db: Path, name: str, version: str = "1.0.0", description: str = "d") -> str:
    spec = db.parent / "spec.yaml"
    spec.write_text(
        "novafabric_spec_version: '1'\nasset_type: tool\n"
        f"name: '{name}'\nversion: {version}\ndescription: {description}\n",
        encoding="utf-8",
    )
    return str(register_asset(validate_spec(spec), spec, db_path=db)["id"])


def _url(name: str, *rest: str) -> str:
    return "/".join(["/api/assets", quote(name, safe=""), *rest])


@pytest.mark.parametrize("name", ["org/search", "a/b/c", "/lead", "double//slash", "c#/tool"])
def test_view(client: TestClient, db: Path, name: str) -> None:
    _register(db, name)

    r = client.get(_url(name, "1.0.0"), headers=H)

    assert r.status_code == 200, r.text
    assert r.json()["name"] == name


def test_diff(client: TestClient, db: Path) -> None:
    _register(db, "org/search", "1.0.0", "one")
    _register(db, "org/search", "2.0.0", "two")

    r = client.get(
        _url("org/search", "diff"),
        params={"from_version": "1.0.0", "to_version": "2.0.0"},
        headers=H,
    )

    assert r.status_code == 200, r.text
    assert r.json()["name"] == "org/search"
    assert not r.json()["identical"]


@pytest.mark.parametrize("name", ["org%2F..%2Fx", "..%2Fx"])
def test_no_route_takes_a_diff_of_a_name_with_dot_segments(
    client: TestClient, name: str
) -> None:
    r = client.get(
        f"/api/assets/{name}/diff?from_version=1.0.0&to_version=2.0.0", headers=H
    )

    assert r.status_code == 404, r.text


@pytest.mark.parametrize("name", ["org%5Cx%2Fy", "a%2Fb%00"])
def test_diff_still_refuses_a_name_that_reads_as_an_escape(
    client: TestClient, name: str
) -> None:
    r = client.get(
        f"/api/assets/{name}/diff?from_version=1.0.0&to_version=2.0.0", headers=H
    )

    assert r.status_code == 400, r.text
    assert r.json()["detail"] == "invalid name"


def test_promote_and_eval(client: TestClient, db: Path) -> None:
    _register(db, "org/search")

    promoted = client.post(
        _url("org/search", "1.0.0", "promote"),
        headers=H,
        json={"confirmed": True, "to_status": "staging"},
    )
    evaluated = client.post(
        _url("org/search", "1.0.0", "eval"), headers=H, json={"confirmed": True}
    )

    assert promoted.status_code == 200, promoted.text
    assert get_asset("org/search", "1.0.0", db_path=db)["status"] == "staging"
    assert evaluated.status_code == 200, evaluated.text


def test_rollback_reaches_the_registry(client: TestClient, db: Path) -> None:
    _register(db, "org/search")

    r = client.post(_url("org/search", "rollback"), headers=H, json={"confirmed": True})

    # There is nothing to roll back to: the refusal is the registry's, not a missing route.
    assert r.status_code == 409, r.text
    assert "org/search" in r.json()["detail"]


def test_delete(client: TestClient, db: Path) -> None:
    _register(db, "org/search")

    r = client.delete(_url("org/search", "1.0.0"), headers=H)

    assert r.status_code == 200, r.text
    assert list_assets(None, None, db_path=db) == []


def test_an_unknown_slash_name_is_a_404_that_names_it(client: TestClient) -> None:
    r = client.get(_url("org/nope", "1.0.0"), headers=H)

    assert r.status_code == 404
    assert "org/nope@1.0.0" in r.json()["detail"]


def test_a_trailing_slash_is_served_without_a_redirect(client: TestClient, db: Path) -> None:
    _register(db, "org/search")

    r = client.get(_url("org/search", "1.0.0") + "/", headers=H, follow_redirects=False)

    assert r.status_code == 200, r.text


def test_a_trailing_slash_delete_never_reaches_another_asset(
    client: TestClient, db: Path
) -> None:
    # Redirected, the decoded "#" would end the path at ".../victim/1.0.0".
    _register(db, "victim")
    _register(db, "victim/1.0.0#x", "2.0.0")

    r = client.delete(_url("victim/1.0.0#x", "2.0.0") + "/", headers=H)

    assert r.status_code == 200, r.text
    assert [a["name"] for a in list_assets(None, None, db_path=db)] == ["victim"]


@pytest.mark.parametrize("verb", ["promote", "eval"])
def test_a_name_that_reads_as_a_post_route_is_not_redirected(
    client: TestClient, db: Path, verb: str
) -> None:
    name = f"victim/1.0.0/{verb}#x"
    _register(db, "victim")

    r = client.post(
        _url(name, "2.0.0", verb) + "/",
        headers=H,
        json={"confirmed": True, "to_status": "staging"},
        follow_redirects=False,
    )

    assert r.status_code not in (200, 307), r.text
    assert get_asset("victim", "1.0.0", db_path=db)["status"] == "development"


@pytest.mark.parametrize(
    ("method", "name", "rest"),
    [
        ("POST", "../db/upgrade#", ("rollback",)),
        ("POST", "a/../../db/upgrade#", ("rollback",)),
        ("DELETE", "../runs/r1#", ("zz",)),
        ("DELETE", "./x#", ("zz",)),
    ],
)
def test_a_name_with_dot_segments_is_never_redirected(
    client: TestClient, method: str, name: str, rest: tuple[str, ...]
) -> None:
    r = client.request(
        method, _url(name, *rest) + "/", headers=H, json={}, follow_redirects=False
    )

    assert r.status_code == 404, r.text


@pytest.mark.parametrize("name", ["org/.hidden", "a..b/c", "v1../x"])
def test_dots_inside_a_segment_still_name_an_asset(
    client: TestClient, db: Path, name: str
) -> None:
    _register(db, name)

    assert client.get(_url(name, "1.0.0"), headers=H).status_code == 200


def test_routes_by_id_are_unchanged(client: TestClient, db: Path) -> None:
    asset_id = _register(db, "org/search")

    for path in (asset_id, f"{asset_id}/approvals", f"{asset_id}/eval-history"):
        r = client.get(f"/api/assets/{path}", headers=H)
        assert r.status_code == 200, (path, r.text)
    redirected = client.get(
        f"/api/assets/{asset_id}/approvals/", headers=H, follow_redirects=False
    )
    assert redirected.status_code == 307


def test_route_templates_are_written_plainly() -> None:
    template = "/api/assets/{name:asset}/{version:asset_version}"

    assert plain_template(template) == "/api/assets/{name}/{version}"
