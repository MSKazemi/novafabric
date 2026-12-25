"""The Storage tab's rebuild button names no backend: the server takes the CLI's.

``nova rebuild-metadata-db`` reads ``--backend`` / ``NOVA_OCS_BACKEND``; the route read only
the request body, so the button's ``{"confirmed": true}`` was always refused as ``local``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.object_capsule_store import backend_router, rebuild  # noqa: E402
from novafabric.object_capsule_store.models import RebuildReport  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "rebuild-token-0123456789abcdef"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}


def _rebuild(tmp_path: Path, **body: Any) -> dict[str, Any]:
    client = TestClient(
        create_app(
            token=TOKEN, capsule_dir=tmp_path / "runs", db_path=tmp_path / "r.db", static_dir=None
        )
    )
    answer = client.post(
        "/api/admin/rebuild-metadata-db", headers=HEADERS, json={"confirmed": True, **body}
    )
    assert answer.status_code == 200, answer.text
    return answer.json()


def _asked_backends(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    asked: list[str] = []
    report = RebuildReport(
        capsules_found=2, time_to_replay_seconds=0.0, integrity_warnings=[], failures=0
    )
    monkeypatch.setattr(backend_router, "make_adapter", lambda backend: asked.append(backend))
    monkeypatch.setattr(rebuild, "require_durable_source", lambda _adapter: None)
    monkeypatch.setattr(rebuild, "rebuild_metadata_db", lambda **_kwargs: report)
    return asked


@pytest.mark.parametrize(("body", "used"), [({}, "s3"), ({"backend": "minio"}, "minio")])
def test_an_unnamed_backend_is_the_one_the_server_is_configured_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: dict[str, str], used: str
) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVA_OCS_BACKEND", "s3")
    asked = _asked_backends(monkeypatch)
    assert _rebuild(tmp_path, **body)["capsules_found"] == 2
    assert asked == [used]


def test_with_no_backend_configured_the_refusal_says_what_to_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("NOVA_OCS_BACKEND", raising=False)
    answer = _rebuild(tmp_path)
    assert answer["ok"] is False
    assert "set NOVA_OCS_BACKEND" in answer["error"]


def _records(audit_file: Path) -> list[dict[str, Any]]:
    lines = audit_file.read_text().splitlines() if audit_file.exists() else []
    records = [json.loads(line) for line in lines]
    return [r for r in records if r["action"] == "rebuild_metadata_db"]


@pytest.fixture()
def audit_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(tmp_path / "audit.jsonl"))
    monkeypatch.setenv("NOVA_OCS_BACKEND", "s3")
    return tmp_path / "audit.jsonl"


def test_a_rebuild_leaves_one_audit_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, audit_file: Path
) -> None:
    _asked_backends(monkeypatch)
    answer = _rebuild(tmp_path, prefix="acme corp")
    (record,) = _records(audit_file)
    assert record["result"] == "ok"
    assert record["args"] == {
        "backend": "s3", "prefix": "acme corp", "target_db": answer["target_db"],
    }
    assert record["cli_equivalent"] == (
        "nova rebuild-metadata-db --backend s3 --prefix 'acme corp' "
        f"--target-db {answer['target_db']}"
    )
    assert record["actor_token_fp"] and TOKEN[:8] not in record["actor_token_fp"]


def test_a_rebuild_with_failures_is_recorded_as_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, audit_file: Path
) -> None:
    _asked_backends(monkeypatch)
    report = RebuildReport(
        capsules_found=2, time_to_replay_seconds=0.0, integrity_warnings=[], failures=1
    )
    monkeypatch.setattr(rebuild, "rebuild_metadata_db", lambda **_kwargs: report)
    assert _rebuild(tmp_path)["ok"] is False
    (record,) = _records(audit_file)
    assert (record["result"], record["error"]) == ("error", "1 capsule(s) failed to rebuild")


def test_a_rebuild_that_raises_is_recorded_without_the_raw_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, audit_file: Path
) -> None:
    _asked_backends(monkeypatch)

    def broken(**_kwargs: Any) -> None:
        raise RuntimeError("store key " + "AKIA" + "Q" * 16)

    monkeypatch.setattr(rebuild, "rebuild_metadata_db", broken)
    answer = _rebuild(tmp_path)
    assert answer["ok"] is False
    (record,) = _records(audit_file)
    assert (record["result"], record["error"]) == ("error", answer["error"])
    assert "QQQQ" not in audit_file.read_text()


def test_a_refused_target_is_recorded_and_an_unconfirmed_request_is_not(
    tmp_path: Path, audit_file: Path
) -> None:
    client = TestClient(
        create_app(
            token=TOKEN, capsule_dir=tmp_path / "runs", db_path=tmp_path / "r.db", static_dir=None
        )
    )
    route = "/api/admin/rebuild-metadata-db"
    assert client.post(route, headers=HEADERS, json={}).status_code == 400
    assert _records(audit_file) == []
    refused = client.post(
        route, headers=HEADERS, json={"confirmed": True, "target_db": "../outside.db"}
    )
    assert refused.status_code == 403
    (record,) = _records(audit_file)
    assert record["result"] == "error"
    assert record["args"]["target_db"] == "../outside.db"


@pytest.mark.parametrize("field", [{"target_db": 5}, {"target_db": ["x"]}, {"prefix": 5}])
def test_a_field_that_is_not_text_is_refused_and_recorded(
    tmp_path: Path, audit_file: Path, field: dict[str, Any]
) -> None:
    client = TestClient(
        create_app(
            token=TOKEN, capsule_dir=tmp_path / "runs", db_path=tmp_path / "r.db", static_dir=None
        )
    )
    answer = client.post(
        "/api/admin/rebuild-metadata-db", headers=HEADERS, json={"confirmed": True, **field}
    )
    assert answer.status_code == 422, answer.text
    (record,) = _records(audit_file)
    assert (record["result"], record["error"]) == ("error", answer.json()["detail"])
    assert not (tmp_path / "home" / "exports").exists() or not any(
        (tmp_path / "home" / "exports").iterdir()
    )
