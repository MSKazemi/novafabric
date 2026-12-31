"""An upload stores the capsule and adds nothing to the server's lineage graph."""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import pytest
import yaml

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.lineage._importer import index_capsule_lineage  # noqa: E402
from novafabric.server import deps  # noqa: E402
from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.config import ServerConfig  # noqa: E402

RUN_ID = "01M8Z7FAMBWQH73PH4WBQJNTJQ"

_EDGE = {
    "schema_version": "0.1.0",
    "edge_id": "01M8Z7FD4SZ5R7GPW1ATTDGNVB",
    "edge_type": "consumed",
    "source": {"kind": "run", "run_id": RUN_ID},
    "target": {"kind": "asset", "asset_ref": "triage@1.0.0", "registry": "local"},
    "direction": "source_to_target",
    "created_at": "2026-12-04T00:32:42Z",
    "emitter": {"name": "novafabric", "version": "0.0.0"},
    "confidence": "observed",
    "capsule_run_id": RUN_ID,
}


def _capsule_zip() -> bytes:
    manifest = {
        "run_id": RUN_ID,
        "status": "success",
        "created_at": "2026-04-15T10:00:00+00:00",
        "command": ["true"],
        "exit_code": 0,
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("capsule.yaml", yaml.safe_dump(manifest))
        zf.writestr("lineage.jsonl", json.dumps(_EDGE) + "\n")
    return buf.getvalue()


def test_upload_adds_no_lineage_and_the_graph_says_it_does_not_know_the_run(
    tmp_path: Path,
) -> None:
    store = tmp_path / "capsules"
    store.mkdir()
    db_path = tmp_path / "registry.db"
    app = create_app(ServerConfig(db_path=str(db_path), insecure_no_auth=True))
    app.dependency_overrides[deps.get_capsule_dir] = lambda: store
    client = TestClient(app, raise_server_exceptions=False)

    response = client.post(
        "/v0/capsules", files={"capsule": ("c.zip", _capsule_zip(), "application/zip")}
    )
    assert response.status_code == 201
    assert (store / RUN_ID / "lineage.jsonl").is_file()

    query = {"ref": RUN_ID, "kind": "run"}
    after_upload = client.get("/v0/lineage/provenance", params=query).json()
    assert after_upload["nodes"] == []
    assert after_upload["known"] is False

    # The control: once the same lineage file is imported, the same query knows the run.
    assert index_capsule_lineage(store / RUN_ID, db_path=db_path).edges_indexed == 1
    after_import = client.get("/v0/lineage/provenance", params=query).json()
    assert after_import["known"] is True
