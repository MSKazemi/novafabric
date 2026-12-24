"""The ``GET /api/version`` contract: schema, golden fixtures and the identity block.

``schemas/dashboard-version.schema.json`` is what a reader may rely on. The golden
documents under ``tests/fixtures/dashboard-version/`` are the pairings a reader has
to cope with (an older server, a newer one, another major, topology on) and the
documents it must not interpret. See
src/novafabric/serve/routers/version_contract.py.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from fastapi import APIRouter, FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from jsonschema import Draft202012Validator  # noqa: E402

from novafabric._capsule_version import CAPSULE_SCHEMA_VERSION  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402
from novafabric.serve.routers.version_contract import (  # noqa: E402
    CAPABILITY_ROUTES,
    VersionContractResponse,
    version_identity,
)
from novafabric.serve.topology import TDP_SUBPROTOCOL  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
SCHEMA_PATH = REPO / "schemas" / "dashboard-version.schema.json"
FIXTURES = REPO / "tests" / "fixtures" / "dashboard-version"

VALID_TOKEN = "test-token-1234567890abcdef"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {VALID_TOKEN}"}

#: Each invalid golden document and where the schema must reject it, so that a
#: fixture which fails for some unrelated reason does not pass for this one.
REJECTED_AT: dict[str, tuple[str, str]] = {
    "missing-api-contract": ("", "required"),
    "contract-not-major-minor": ("api_contract", "pattern"),
    "capability-not-a-name": ("capabilities/1", "type"),
    "identity-without-format-version": ("identity", "required"),
    "identity-unknown-format-version": ("identity/format_version", "const"),
    "capsule-schema-not-a-version": ("identity/artifact_schemas/run_capsule", "pattern"),
    "topology-without-a-protocol": ("identity/topology_protocols/tdp", "minItems"),
    "identity-is-null": ("identity", "type"),
    "access-is-null": ("access", "type"),
}


def _schema() -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    return loaded


def _golden(kind: str, name: str) -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads((FIXTURES / kind / f"{name}.json").read_text("utf-8"))
    return loaded


def _names(kind: str) -> list[str]:
    return sorted(p.stem for p in (FIXTURES / kind).glob("*.json"))


def _served(tmp_path: Path, **kwargs: object) -> dict[str, Any]:
    base = tmp_path / "runs"
    base.mkdir(exist_ok=True)
    app = create_app(
        token=VALID_TOKEN,
        capsule_dir=base,
        db_path=tmp_path / "r.db",
        static_dir=None,
        **kwargs,  # type: ignore[arg-type]
    )
    with TestClient(app) as client:
        response = client.get("/api/version", headers=HEADERS)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


class TestSchema:
    def test_is_a_valid_schema(self) -> None:
        Draft202012Validator.check_schema(_schema())

    @pytest.mark.parametrize("name", _names("valid"))
    def test_valid_golden_document(self, name: str) -> None:
        document = _golden("valid", name)
        Draft202012Validator(_schema()).validate(document)
        VersionContractResponse.model_validate(document)

    @pytest.mark.parametrize("name", _names("invalid"))
    def test_invalid_golden_document(self, name: str) -> None:
        errors = Draft202012Validator(_schema()).iter_errors(_golden("invalid", name))
        found = {("/".join(map(str, e.absolute_path)), str(e.validator)) for e in errors}
        assert found == {REJECTED_AT[name]}

    def test_every_expected_rejection_has_its_document(self) -> None:
        assert _names("invalid") == sorted(REJECTED_AT)
        assert _names("valid"), "no valid golden documents found"

    def test_golden_capability_names_are_real(self) -> None:
        current = _golden("valid", "current")["capabilities"]
        assert set(current) <= set(CAPABILITY_ROUTES)


class TestServedIdentity:
    def test_default_server(self, tmp_path: Path) -> None:
        body = _served(tmp_path)
        Draft202012Validator(_schema()).validate(body)
        golden = _golden("valid", "current")
        assert body["identity"] == golden["identity"]
        assert body["access"] == golden["access"]
        assert body["capabilities"] == golden["capabilities"]
        assert body["api_contract"] == golden["api_contract"]
        assert body["identity"]["artifact_schemas"]["run_capsule"] == CAPSULE_SCHEMA_VERSION

    def test_topology_adds_its_wire_protocols(self, tmp_path: Path) -> None:
        pytest.importorskip("pyarrow")
        from novafabric.serve.topology.ads_encoder import SCHEMA_IDS

        body = _served(tmp_path, topology_enabled=True)
        Draft202012Validator(_schema()).validate(body)
        assert body["identity"] == _golden("valid", "topology")["identity"]
        assert body["identity"]["topology_protocols"] == {
            "tdp": [TDP_SUBPROTOCOL],
            "ads_schema_ids": sorted(SCHEMA_IDS.values()),
        }

    def test_tv5_alone_names_no_protocol(self, tmp_path: Path) -> None:
        # TV-5 messages carry no version, so none is claimed for them.
        extra = APIRouter()

        @extra.get("/api/tv5/windows")
        async def _windows() -> dict[str, list[str]]:
            return {"windows": []}

        body = _served(tmp_path, extra_routers=[extra])
        assert "topology_live" in body["capabilities"]
        assert "topology_protocols" not in body["identity"]

    def test_no_field_the_schema_does_not_name(self, tmp_path: Path) -> None:
        body = _served(tmp_path, topology_enabled=True)
        schema = _schema()
        identity = schema["$defs"]["identity"]["properties"]
        assert set(body) <= set(schema["properties"])
        assert set(body["identity"]) <= set(identity)
        for part in ("artifact_schemas", "topology_protocols"):
            assert set(body["identity"][part]) <= set(identity[part]["properties"])

    def test_an_app_without_the_stream_names_no_protocol(self) -> None:
        assert "topology_protocols" not in version_identity(FastAPI())
