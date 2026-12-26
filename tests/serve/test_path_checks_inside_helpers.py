"""Helpers that open a caller-named path check it themselves, not only their routes.

Acceptance criteria:

* ``sealed_capsule`` treats a ``run_id`` that is not one safe path segment as
  sealed (fail closed);
* the verify route answers an unusable ``unseal-record.json`` with a fixed
  message, nothing taken from the exception;
* ``load_profile_confined`` and ``CapsuleWatcher.ingest_confined`` accept a
  path only under the server's read roots, and the server calls only these;
* ``load_profile`` and ``CapsuleWatcher.ingest_one`` read any path, as before.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from novafabric.compliance.audit.loader import load_profile, load_profile_confined
from novafabric.serve.app import create_app
from novafabric.serve.capsule_watcher import CapsuleWatcher
from novafabric.server import capsule_delete

TOKEN = "t" * 32
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}

_PROFILE = {
    "id": "mine",
    "name": "Mine",
    "framework": "EX",
    "version": "1",
    "controls": [
        {
            "id": "EX-1",
            "title": "Logging",
            "description": "Model calls are recorded.",
            "evidence_requirements": [
                {"evidence_type": "model_calls", "description": "calls"}
            ],
        }
    ],
}


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "user"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    monkeypatch.delenv("NOVAFABRIC_SERVE_PATH_ROOTS", raising=False)
    (tmp_path / "home").mkdir()


@pytest.fixture
def store(tmp_path: Path) -> Path:
    d = tmp_path / "data" / "capsules"
    d.mkdir(parents=True)
    return d


def _capsule(base: Path, run_id: str) -> Path:
    cap = base / run_id
    cap.mkdir(parents=True)
    (cap / "capsule.yaml").write_text(
        yaml.safe_dump({"run_id": run_id, "status": "success", "command": ["x"]})
    )
    return cap


def _profile_file(directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "mine.yaml"
    path.write_text(yaml.safe_dump(_PROFILE))
    return path


def _client(store: Path, tmp_path: Path) -> TestClient:
    app = create_app(
        token=TOKEN, capsule_dir=store, db_path=tmp_path / "registry.db", static_dir=None
    )
    return TestClient(app)


# ── sealed_capsule ──────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "run_id", ["", ".", "..", "a/b", "../other", "/etc", "a\\b", "a\x00b"]
)
def test_seal_check_fails_closed_for_a_name_that_is_not_one_segment(
    store: Path, run_id: str
) -> None:
    assert capsule_delete.sealed_capsule(store, run_id) is True


def test_seal_check_still_reads_a_store_reached_through_a_link(
    store: Path, tmp_path: Path
) -> None:
    (_capsule(store, "sealed") / ".seal").mkdir()
    _capsule(store, "plain")
    linked = tmp_path / "linked"
    os.symlink(store, linked)

    assert capsule_delete.sealed_capsule(linked, "sealed") is True
    assert capsule_delete.sealed_capsule(linked, "plain") is False


# ── verify route ────────────────────────────────────────────────────────────


@pytest.mark.parametrize("record", ["not json", '{"events": []}'])
def test_verify_answers_an_unusable_unseal_record_with_a_fixed_message(
    store: Path, tmp_path: Path, record: str
) -> None:
    (_capsule(store, "run-1") / "unseal-record.json").write_text(record)

    with _client(store, tmp_path) as client:
        response = client.post("/api/runs/run-1/verify", headers=HEADERS)

    assert response.status_code == 200, response.text
    assert response.json() == {
        "sealed": False,
        "unseal_record_unusable": True,
        "configured": None,
        "message": (
            "unseal-record.json cannot be used; this capsule is not verified. "
            "Run `nova verify` on this capsule for the details."
        ),
        "not_covered_by_seal": None,
        "sealed_manifest_digest": None,
        "sealed_manifest_digest_status": "not_sealed",
    }


# ── load_profile_confined ───────────────────────────────────────────────────


def test_a_confined_load_refuses_a_file_outside_the_read_roots(tmp_path: Path) -> None:
    outside = _profile_file(tmp_path / "elsewhere")

    with pytest.raises(ValueError, match="refused"):
        load_profile_confined(str(outside))


def test_a_confined_load_refuses_a_link_that_leaves_the_read_roots(tmp_path: Path) -> None:
    link = tmp_path / "home" / "link.yaml"
    os.symlink(_profile_file(tmp_path / "elsewhere"), link)

    with pytest.raises(ValueError, match="refused"):
        load_profile_confined(str(link))


def test_a_confined_load_reads_inside_the_read_roots(tmp_path: Path, store: Path) -> None:
    in_home = _profile_file(tmp_path / "home" / "profiles")
    in_store = _profile_file(store / "profiles")

    assert load_profile_confined(str(in_home)).id == "mine"
    assert load_profile_confined(str(in_store), capsule_dir=store).id == "mine"
    assert load_profile_confined("nist-ai-rmf").controls
    with pytest.raises(ValueError, match="Unknown profile"):
        load_profile_confined("no-such-profile")


def test_load_profile_still_reads_the_file_it_is_given(tmp_path: Path) -> None:
    assert load_profile(str(_profile_file(tmp_path / "elsewhere"))).id == "mine"


@pytest.mark.parametrize(
    ("method", "url", "body"),
    [
        ("GET", "/api/compliance/audit/map?profile={profile}", None),
        ("POST", "/api/evidence/run-1/bind", {"profile": "{profile}"}),
    ],
)
def test_routes_still_read_a_profile_in_the_capsule_store(
    store: Path, tmp_path: Path, method: str, url: str, body: dict[str, str] | None
) -> None:
    _capsule(store, "run-1")
    profile = str(_profile_file(store / "profiles"))
    if body:
        body = {key: value.format(profile=profile) for key, value in body.items()}

    with _client(store, tmp_path) as client:
        response = client.request(
            method, url.format(profile=profile), headers=HEADERS, json=body
        )

    assert response.status_code == 200, response.text
    assert response.json().get("ok", True) is True, response.text


# ── CapsuleWatcher.ingest_confined ──────────────────────────────────────────


def _watcher(store: Path, tmp_path: Path) -> CapsuleWatcher:
    return CapsuleWatcher(store, db_path=tmp_path / "registry.db", backend="polling")


def test_a_confined_ingest_refuses_a_path_outside_the_read_roots(
    store: Path, tmp_path: Path
) -> None:
    outside = _capsule(tmp_path / "elsewhere", "out")
    _capsule(store, "by-name")
    os.symlink(store / "by-name", store / "linked")
    watcher = _watcher(store, tmp_path)

    assert watcher.ingest_confined(outside) == (False, False)
    assert watcher.ingest_confined(str(outside)) == (False, False)
    assert watcher.ingest_confined("../../elsewhere/out") == (False, False)
    assert watcher.ingest_confined("..") == (False, False)
    assert watcher.ingest_confined("linked") == (False, False)


def test_a_confined_ingest_reads_a_name_and_paths_inside_the_read_roots(
    store: Path, tmp_path: Path
) -> None:
    _capsule(store, "by-name")
    in_store = _capsule(store, "by-path")
    in_home = _capsule(tmp_path / "home" / "imports", "in-home")
    watcher = _watcher(store, tmp_path)

    assert watcher.ingest_confined("by-name") == (True, True)
    assert watcher.ingest_confined(in_store) == (True, True)
    assert watcher.ingest_confined(str(in_home)) == (True, True)


def test_a_confined_ingest_accepts_a_capsule_that_is_itself_a_configured_root(
    store: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _capsule(tmp_path / "elsewhere", "root-run")
    monkeypatch.setenv("NOVAFABRIC_SERVE_PATH_ROOTS", str(root))

    assert _watcher(store, tmp_path).ingest_confined(root) == (True, True)


def test_ingest_one_still_reads_the_path_it_is_given(store: Path, tmp_path: Path) -> None:
    outside = _capsule(tmp_path / "elsewhere", "out")

    assert _watcher(store, tmp_path).ingest_one(str(outside)) == (True, True)


# ── the server calls only the confined forms ────────────────────────────────


def test_no_server_module_calls_an_unconfined_form() -> None:
    package = Path(capsule_delete.__file__).parents[1]
    unconfined = re.compile(r"\bload_profile\(|\.ingest_one\(")

    found = [
        f"{module.relative_to(package)}:{number}"
        for folder in ("serve", "server")
        for module in sorted((package / folder).rglob("*.py"))
        for number, line in enumerate(module.read_text().splitlines(), start=1)
        if unconfined.search(line)
    ]

    assert found == []
