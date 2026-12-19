"""A refused export names the run, not the server's directory.

The client of ``nova serve`` gets the run id; the capsule's path goes to the server log.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import pytest
import yaml

pytest.importorskip("fastapi")

from compliance.export.test_seal_invalid_is_refused import (  # noqa: E402
    _damage,
    _sealed_capsule,
    _unsealed_capsule,
)
from fastapi.testclient import TestClient  # noqa: E402

from novafabric.evidence.bundle import (  # noqa: E402
    CapsuleValidationError,
    _set_member_run_ids,
)
from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "refusal-path-token"
HEADERS = {"host": "127.0.0.1:4321", "authorization": f"Bearer {TOKEN}"}


@pytest.fixture()
def stack(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[TestClient, Path]:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    store = tmp_path / "runs"
    store.mkdir()
    app = create_app(token=TOKEN, capsule_dir=store, db_path=tmp_path / "registry.db")
    return TestClient(app), store


@pytest.mark.parametrize(
    "route",
    [
        "/api/compliance/export/ropa",
        "/api/compliance/examiner/pccp",
        "/api/compliance/examiner/bagit",
        "/api/compliance/examiner/iso42001",
    ],
)
def test_a_broken_seal_refusal_names_the_run_and_logs_the_path(
    stack: tuple[TestClient, Path], caplog: pytest.LogCaptureFixture, route: str
) -> None:
    client, store = stack
    cap = _sealed_capsule(store, "cap")
    _damage(cap, "edit-stream", store.parent)
    body: dict[str, Any] = {"run_id": "cap", "period": "2023-01-01/2025-12-31"}

    with caplog.at_level(logging.WARNING, logger="novafabric.serve.app"):
        resp = client.post(route, headers=HEADERS, json=body)

    assert resp.status_code == 409, resp.text
    assert "capsule cap:" in resp.json()["detail"]
    assert str(store.parent) not in resp.text
    assert str(cap) in caplog.text


def test_a_pccp_refusal_over_the_baseline_names_the_baseline_run(
    stack: tuple[TestClient, Path],
) -> None:
    client, store = stack
    _unsealed_capsule(store, "proposed")
    base = _sealed_capsule(store, "base")
    _damage(base, "edit-stream", store.parent)

    resp = client.post(
        "/api/compliance/examiner/pccp",
        headers=HEADERS,
        json={"run_id": "proposed", "baseline_run_id": "base"},
    )

    assert resp.status_code == 409, resp.text
    assert "capsule base:" in resp.json()["detail"]
    assert str(store.parent) not in resp.text


def test_a_rocrate_refusal_over_an_unusable_manifest_names_no_path(
    stack: tuple[TestClient, Path], caplog: pytest.LogCaptureFixture
) -> None:
    client, store = stack
    cap = store / "cap"
    (cap / "capsule.yaml").mkdir(parents=True)

    with caplog.at_level(logging.WARNING, logger="novafabric.serve.app"):
        resp = client.post(
            "/api/compliance/export/rocrate", headers=HEADERS, json={"run_id": "cap"}
        )

    assert resp.status_code == 422, resp.text
    assert "capsule.yaml" in resp.json()["detail"]
    assert str(store.parent) not in resp.text
    assert str(cap) in caplog.text


@pytest.mark.parametrize("second_run_id", ["same", "../escaped"])
def test_a_capsule_set_refusal_names_the_member_not_its_path(
    tmp_path: Path, second_run_id: str
) -> None:
    """``nova serve`` returns this message as the cart export's 422 detail."""
    members = []
    for name, run_id in (("first", "same"), ("second", second_run_id)):
        member = tmp_path / name
        member.mkdir()
        (member / "capsule.yaml").write_text(yaml.safe_dump({"run_id": run_id}))
        members.append(member)

    with pytest.raises(CapsuleValidationError) as refused:
        _set_member_run_ids(members)

    assert "capsule second:" in str(refused.value)
    assert str(tmp_path) not in str(refused.value)
