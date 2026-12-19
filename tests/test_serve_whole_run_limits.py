"""The routes that load a whole run hold it to the limits of the run detail (ADR-0339).

On a shared server a run over a limit is refused before the route's reader is given
it; a local server has only the limits that are set.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve.app import create_app  # noqa: E402
from novafabric.serve.diff_limits import DEFAULT_MAX_DIFF_VALUES  # noqa: E402

TOKEN = "test-token-1234567890abcdef"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}
RUN = "run-a"
SETTINGS = (
    "NOVA_SERVE_MAX_DIFF_CALLS", "NOVA_SERVE_MAX_DIFF_BYTES", "NOVA_SERVE_MAX_DIFF_VALUES",
    "NOVA_SERVE_MAX_DIFF_DEPTH", "NOVA_SERVE_MAX_DIFF_MANIFEST_BYTES",
    "NOVA_OIDC_ISSUER", "NOVA_OIDC_CLIENT_ID",
)

#: Every route that loads one run whole: (method, url, body).
ROUTES: list[tuple[str, str, dict[str, Any] | None]] = [
    ("GET", f"/api/runs/{RUN}/diagnose", None),
    ("POST", f"/api/runs/{RUN}/replay/forensic", {"confirmed": True}),
    ("POST", f"/api/runs/{RUN}/replay/dry-run", {"confirmed": True}),
    ("POST", f"/api/runs/{RUN}/replay/semantic", {"confirmed": True}),
    ("POST", f"/api/runs/{RUN}/replay/exact", {"confirmed": True}),
    ("POST", f"/api/runs/{RUN}/validate", None),
    ("POST", f"/api/runs/{RUN}/export-system-card", None),
    ("GET", f"/api/assure/{RUN}", None),
    ("GET", f"/api/evidence/completeness/{RUN}", None),
    ("POST", f"/api/evidence/{RUN}", {"confirmed": True}),
    ("POST", "/api/lineage/export-prov", {"run_id": RUN}),
    ("POST", "/api/compliance/export/aibom", {"run_id": RUN}),
    ("POST", "/api/compliance/export/rocrate", {"run_id": RUN}),
    ("POST", "/api/compliance/export/c2pa", {"run_id": RUN}),
    ("POST", "/api/aibom/generate", {"run_id": RUN}),
]
IDS = [url.removeprefix("/api/").replace(RUN, "id") for _, url, _ in ROUTES]


@pytest.fixture(autouse=True)
def _isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name in SETTINGS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "userhome"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))


def _capsule(tmp_path: Path, name: str = RUN, *, tools: str = "") -> Path:
    cap = tmp_path / "runs" / name
    cap.mkdir(parents=True)
    (cap / "capsule.yaml").write_text(f"run_id: {name}\nstatus: success\n")
    (cap / "env.lock").write_text("")
    (cap / "model-calls.jsonl").write_text("")
    (cap / "tool-calls.jsonl").write_text(tools)
    return cap


def _client(tmp_path: Path, **kwargs: Any) -> TestClient:
    return TestClient(
        create_app(
            token=TOKEN, capsule_dir=tmp_path / "runs", db_path=tmp_path / "registry.db",
            static_dir=None, **kwargs,
        ),
        raise_server_exceptions=False,
    )


def _records(count: int) -> str:
    record = {"tool_call_id": "TC-1", "tool_name": "search", "result": "x" * 40}
    return (json.dumps(record) + "\n") * count


@pytest.mark.parametrize(("method", "url", "body"), ROUTES, ids=IDS)
def test_a_run_over_a_limit_is_refused_and_named(
    tmp_path: Path, method: str, url: str, body: dict[str, Any] | None
) -> None:
    cap = _capsule(tmp_path, tools=_records(10))
    before = sorted(p.name for p in cap.iterdir())
    with _client(tmp_path, max_diff_bytes=100) as client:
        response = client.request(method, url, headers=HEADERS, json=body)
    assert response.status_code == 413, response.text
    detail = response.json()["detail"]
    for part in ("record files of this run", "100 bytes", "--max-diff-bytes",
                 "NOVA_SERVE_MAX_DIFF_BYTES", "command line"):
        assert part in detail
    assert "limit=" not in detail  # these routes take no pages
    assert sorted(p.name for p in cap.iterdir()) == before  # nothing was written


@pytest.mark.parametrize(("method", "url", "body"), ROUTES, ids=IDS)
def test_a_run_within_the_limits_is_not_refused(
    tmp_path: Path, method: str, url: str, body: dict[str, Any] | None
) -> None:
    _capsule(tmp_path, tools=_records(10))
    with _client(tmp_path) as client:  # the shared-server defaults
        response = client.request(method, url, headers=HEADERS, json=body)
    assert response.status_code != 413, response.text


@pytest.mark.parametrize(("loopback", "status"), [(False, 413), (True, 200)],
                         ids=["shared", "local"])
def test_the_value_default_applies_on_a_shared_server_only(
    tmp_path: Path, loopback: bool, status: int
) -> None:
    values = DEFAULT_MAX_DIFF_VALUES // 3 + 10  # "{}," counts three
    _capsule(tmp_path, tools='{"arguments":[' + ",".join(["{}"] * values) + "]}\n")
    with _client(tmp_path, loopback_bind=loopback) as client:
        response = client.get(f"/api/runs/{RUN}/diagnose", headers=HEADERS)
    assert response.status_code == status, response.text[:200]


@pytest.mark.parametrize(
    ("option", "words"),
    [("max_diff_calls", "records"), ("max_diff_depth", "nested"),
     ("max_diff_manifest_bytes", "capsule.yaml")],
)
def test_each_limit_is_held_on_a_local_server_when_set(
    tmp_path: Path, option: str, words: str
) -> None:
    _capsule(tmp_path, tools='{"arguments":[[]]}\n' * 3)
    with _client(tmp_path, loopback_bind=True, **{option: 2}) as client:
        response = client.get(f"/api/runs/{RUN}/diagnose", headers=HEADERS)
    assert response.status_code == 413
    assert words in response.json()["detail"]


def test_generating_every_aibom_counts_a_run_over_a_limit_as_failed(tmp_path: Path) -> None:
    small = _capsule(tmp_path, "run-small")
    large = _capsule(tmp_path, "run-large", tools=_records(10))
    with _client(tmp_path, max_diff_bytes=100) as client:
        response = client.post("/api/aibom/generate", headers=HEADERS, json={"all": True})
    assert response.status_code == 200
    result = response.json()
    assert (result["written"], result["failed"], result["ok"]) == (1, 1, False)
    assert result["errors"][0].startswith("run-large: ")
    assert "--max-diff-bytes" in result["errors"][0]
    assert (small / "aibom.json").is_file()
    assert not (large / "aibom.json").exists()


def test_a_record_file_that_is_a_link_is_left_to_the_route(tmp_path: Path) -> None:
    """The check never follows a link, so a linked file counts as nothing."""
    cap = _capsule(tmp_path)
    outside = tmp_path / "outside.jsonl"
    outside.write_text(_records(10))
    (cap / "tool-calls.jsonl").unlink()
    (cap / "tool-calls.jsonl").symlink_to(outside)
    with _client(tmp_path, max_diff_bytes=100) as client:
        response = client.get(f"/api/runs/{RUN}/diagnose", headers=HEADERS)
    assert response.status_code != 413


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads any file")
def test_an_unreadable_record_file_is_left_to_the_route(tmp_path: Path) -> None:
    """The check does not turn a file it cannot open into a 500."""
    cap = _capsule(tmp_path, tools=_records(1))
    (cap / "tool-calls.jsonl").chmod(0)
    with _client(tmp_path) as client:
        response = client.get(f"/api/runs/{RUN}/diagnose", headers=HEADERS)
    assert response.status_code == 200, response.text
