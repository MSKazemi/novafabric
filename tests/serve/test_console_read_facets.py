"""A ``facets`` that is not a mapping is a damaged record, never "nothing recorded"."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "t" * 32
RUN = "01HZZZZZZZZZZZZZZZZZZZZZZA"
SECRET = "outside-9f27c1"
#: Every read of a run's embodied, frontier-safety or science-provenance facet.
ROUTES = (
    "embodied-odd-show",
    "embodied-sim2real-show",
    "embodied-sim2real-verify",
    "embodied-teleop-list",
    "embodied-timing-show",
    "embodied-trajectory-verify",
    "safety-control-show",
    "safety-signal-list",
    "safety-tripwire-list",
    "science-instrument-show",
    "science-lab-show",
    "science-lab-verify",
    "science-receipt-verify",
)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    (home / "capsules" / RUN).mkdir(parents=True)
    for name in ("NOVAFABRIC_CAPSULE_DIR", "NOVAFABRIC_SERVE_TENANCY", "NOVAFABRIC_DB_PATH"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("NOVAFABRIC_SERVE_PATH_ROOTS", raising=False)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / "config"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home / "nova"))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(home / "nova" / "audit.jsonl"))
    return home


@pytest.mark.parametrize("facets", [SECRET, [SECRET], "", 0], ids=["text", "list", "empty", "zero"])
@pytest.mark.parametrize("route", ROUTES)
def test_facets_that_are_not_a_mapping_are_refused_without_their_value(
    home: Path, tmp_path: Path, route: str, facets: object
) -> None:
    (home / "capsules" / RUN / "capsule.yaml").write_text(
        json.dumps({"run_id": RUN, "facets": facets}), encoding="utf-8"
    )
    client = TestClient(
        create_app(token=TOKEN, capsule_dir=home / "capsules", console_read_enabled=True),
        base_url="http://127.0.0.1",
        headers={"Authorization": f"Bearer {TOKEN}"},
        raise_server_exceptions=False,
    )

    response = client.post(f"/api/console/read/{route}", json={"run_id": RUN})

    assert response.status_code == 422, response.text
    assert SECRET not in response.text
    assert str(tmp_path) not in response.text
