"""``GET /api/version`` — version identity and served capabilities (issues #263, #283).

The capability list must be read off the routes the running app mounts, never
claimed: a flag-dependent route is absent until its flag mounts it, and every
name in ``CAPABILITY_ROUTES`` must point at a route the app can really serve.
See src/novafabric/serve/routers/version_contract.py.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from importlib import metadata as importlib_metadata
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from fastapi import APIRouter, FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve.app import create_app  # noqa: E402
from novafabric.serve.authz import ROUTE_SCOPES, Scope  # noqa: E402
from novafabric.serve.introspect import iter_routes  # noqa: E402
from novafabric.serve.routers.version_contract import (  # noqa: E402
    API_CONTRACT_VERSION,
    CAPABILITY_ROUTES,
    FLAG_DEPENDENT_CAPABILITIES,
    build_version_contract_router,
    served_capabilities,
    version_payload,
)

REPO = Path(__file__).resolve().parents[2]
VERSION_TS = REPO / "ui" / "dashboard" / "src" / "lib" / "versionContract.ts"

VALID_TOKEN = "test-token-1234567890abcdef"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {VALID_TOKEN}"}

#: Every capability that does not depend on a `nova serve` flag.
ALWAYS_SERVED = set(CAPABILITY_ROUTES) - FLAG_DEPENDENT_CAPABILITIES


def _app(tmp_path: Path, **kwargs: object) -> FastAPI:
    base = tmp_path / "runs"
    base.mkdir(exist_ok=True)
    return create_app(
        token=VALID_TOKEN,
        capsule_dir=base,
        db_path=tmp_path / "r.db",
        static_dir=None,
        **kwargs,  # type: ignore[arg-type]
    )


@pytest.fixture()
def client(tmp_path: Path) -> Iterator[TestClient]:
    with TestClient(_app(tmp_path)) as c:
        yield c


def _installed_version() -> str:
    try:
        return importlib_metadata.version("novafabric")
    except importlib_metadata.PackageNotFoundError:
        return "unknown"


class TestEndpoint:
    def test_reports_version_contract_and_capabilities(self, client: TestClient) -> None:
        r = client.get("/api/version", headers=HEADERS)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["service"] == "nova-serve"
        assert body["version"] == _installed_version()
        assert body["api_contract"] == API_CONTRACT_VERSION
        assert isinstance(body["build_sha"], str) and body["build_sha"]
        assert body["build_sha_source"] in {"stamp", "git", "unknown"}
        assert body["capabilities"] == sorted(body["capabilities"])
        assert set(body["capabilities"]) == ALWAYS_SERVED
        assert body["flag_dependent"] == sorted(FLAG_DEPENDENT_CAPABILITIES)

    def test_requires_a_token(self, client: TestClient) -> None:
        r = client.get("/api/version", headers={"host": "127.0.0.1:4321"})
        assert r.status_code == 401

    def test_wrong_token_is_refused(self, client: TestClient) -> None:
        r = client.get(
            "/api/version",
            headers={"host": "127.0.0.1:4321", "Authorization": "Bearer wrong-token-000000000000"},
        )
        assert r.status_code == 401

    def test_is_read_scoped(self) -> None:
        assert ROUTE_SCOPES[("GET", "/api/version")] is Scope.read

    def test_topology_flag_adds_the_topology_capability(self, tmp_path: Path) -> None:
        with TestClient(_app(tmp_path, topology_enabled=True)) as c:
            body = c.get("/api/version", headers=HEADERS).json()
        assert "topology" in body["capabilities"]

    def test_caller_mounted_router_is_seen(self, tmp_path: Path) -> None:
        # `nova serve --tv5` passes the TV-5 router via extra_routers; the
        # capability appears only because the route is really mounted.
        extra = APIRouter()

        @extra.get("/api/tv5/windows")
        async def _windows() -> dict[str, list[str]]:
            return {"windows": []}

        with TestClient(_app(tmp_path, extra_routers=[extra])) as c:
            body = c.get("/api/version", headers=HEADERS).json()
        assert "topology_live" in body["capabilities"]
        assert "topology" not in body["capabilities"]


class TestDerivation:
    def test_nothing_mounted_means_nothing_claimed(self) -> None:
        assert served_capabilities(FastAPI()) == []

    def test_a_missing_route_drops_only_its_capability(self) -> None:
        app = FastAPI()

        @app.get("/api/runs")
        async def _runs() -> dict[str, int]:
            return {"count": 0}

        assert served_capabilities(app) == ["runs"]

    def test_method_must_match_too(self) -> None:
        app = FastAPI()

        @app.post("/api/runs")  # wrong method for the `runs` capability
        async def _runs() -> dict[str, int]:
            return {"count": 0}

        assert served_capabilities(app) == []

    def test_payload_passes_injected_identity_through(self) -> None:
        body = version_payload(FastAPI(), package_version="9.9.9", build_sha="unknown")
        assert body["version"] == "9.9.9"
        assert body["build_sha"] == "unknown"
        assert body["capabilities"] == []

    def test_router_factory_uses_injected_callables(self) -> None:
        app = FastAPI()
        app.include_router(
            build_version_contract_router(
                lambda: None, package_version=lambda: "1.2.3", build_sha=lambda: "abc1234"
            )
        )
        with TestClient(app) as c:
            body = c.get("/api/version").json()
        assert body["version"] == "1.2.3"
        assert body["build_sha"] == "abc1234"
        assert body["build_sha_source"] == "unknown", "no source injected: never claimed"
        assert body["capabilities"] == []  # only /api/version itself is mounted

    @pytest.mark.parametrize("source", ["stamp", "git", "unknown"])
    def test_router_reports_the_injected_source(self, source: str) -> None:
        app = FastAPI()
        app.include_router(
            build_version_contract_router(
                lambda: None,
                package_version=lambda: "1.2.3",
                build_sha=lambda: "abc1234",
                build_sha_source=lambda: source,
            )
        )
        with TestClient(app) as c:
            body = c.get("/api/version").json()
        assert (body["build_sha"], body["build_sha_source"]) == ("abc1234", source)


class TestCapabilityMapIsReal:
    def test_every_capability_route_is_classified(self) -> None:
        unclassified = {
            name: pair for name, pair in CAPABILITY_ROUTES.items() if pair not in ROUTE_SCOPES
        }
        assert not unclassified, f"capability routes missing from ROUTE_SCOPES: {unclassified}"

    def test_every_always_served_capability_is_mounted_by_default(self, tmp_path: Path) -> None:
        app = _app(tmp_path)
        mounted = {(m, info.path) for info in iter_routes(app) for m in info.methods}
        stale = {
            name: CAPABILITY_ROUTES[name]
            for name in ALWAYS_SERVED
            if CAPABILITY_ROUTES[name] not in mounted
        }
        assert not stale, f"capability names a route the app does not mount: {stale}"

    def test_flag_dependent_capabilities_are_absent_by_default(self, tmp_path: Path) -> None:
        assert not (set(served_capabilities(_app(tmp_path))) & FLAG_DEPENDENT_CAPABILITIES)

    def test_contract_version_is_major_minor(self) -> None:
        assert re.fullmatch(r"\d+\.\d+", API_CONTRACT_VERSION)

    def test_dashboard_is_built_for_this_contract(self) -> None:
        # The dashboard's own copy must move with this one; a mismatch inside
        # one commit means a contract bump touched only one side.
        text = VERSION_TS.read_text(encoding="utf-8")
        m = re.search(r"DASHBOARD_API_CONTRACT\s*=\s*'([^']+)'", text)
        assert m, f"DASHBOARD_API_CONTRACT not found in {VERSION_TS}"
        assert m.group(1) == API_CONTRACT_VERSION
