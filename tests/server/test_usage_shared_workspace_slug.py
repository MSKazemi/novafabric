"""Usage is metered by workspace slug, which is unique only within an organization.

A non-privileged viewer therefore sees a slug's rows only when it names one workspace.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.server import usage, workspace_store  # noqa: E402
from novafabric.server.api_keys import create_key  # noqa: E402
from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.auth import AuthContext  # noqa: E402
from novafabric.server.config import RateLimitsConfig, ServerConfig  # noqa: E402
from novafabric.server.quotas import QuotaDecision, _collect_decisions  # noqa: E402
from novafabric.server.usage_export import chargeback_rows  # noqa: E402


@pytest.fixture(autouse=True)
def _close_anchors() -> Iterator[None]:
    yield
    usage.close_anchors()


@pytest.fixture
def db_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db = tmp_path / "usage.db"
    monkeypatch.setenv("NOVAFABRIC_DB_PATH", str(db))
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(tmp_path / "capsules"))
    return db


def _seen(db: Path, *, shared: bool) -> dict[str, str]:
    """The two usage answers for a reader of globex's ``dev`` and ``solo``."""
    workspace_store.ensure_default(db_path=db)
    acme = workspace_store.create_org("acme", "Acme", "t", db_path=db)
    globex = workspace_store.create_org("globex", "Globex", "t", db_path=db)
    if shared:
        workspace_store.create_workspace(acme["id"], "dev", "Dev", "t", db_path=db)
    key, _ = create_key("bob@x", ["reader"], actor="t", db_path=db)
    for slug in ("dev", "solo"):
        ws = workspace_store.create_workspace(globex["id"], slug, slug, "t", db_path=db)
        workspace_store.add_membership("bob@x", "workspace", ws["id"], "reader", "t", db_path=db)
    for slug, org in (("dev", "acme" if shared else "globex"), ("solo", "globex")):
        usage.record_capsule_upload(
            run_id=f"r-{slug}",
            size_bytes=10,
            attribution=usage.Attribution(workspace=slug, org=org, source="key"),
            actor="t",
            db_path=db,
        )
    config = ServerConfig(
        db_path=str(db),
        insecure_no_auth=True,
        i_accept_shared_capsule_store=True,
        rate_limits=RateLimitsConfig(enabled=False),
    )
    client = TestClient(create_app(config), base_url="http://127.0.0.1")
    headers = {"Authorization": f"Bearer {key}"}
    answers: dict[str, str] = {}
    for url in ("/v0/usage", "/v0/usage/export"):
        response = client.get(url, headers=headers)
        assert response.status_code == 200
        answers[url] = response.text
    return answers


def test_slug_naming_one_workspace_is_shown(db_path: Path) -> None:
    for text in _seen(db_path, shared=False).values():
        assert "dev" in text and "solo" in text


def test_slug_shared_between_organizations_is_not_shown(db_path: Path) -> None:
    for text in _seen(db_path, shared=True).values():
        assert "solo" in text
        assert "dev" not in text and "acme" not in text


def _upload(db: Path, org: str, run_id: str, size: int, *, month: int) -> None:
    usage.record_capsule_upload(
        run_id=run_id,
        size_bytes=size,
        attribution=usage.Attribution(workspace="dev", org=org, source="membership"),
        actor="t",
        db_path=db,
        now=datetime(2026, month, 15, tzinfo=timezone.utc),
    )


def _billed(db: Path, period: str) -> dict[tuple[str, str], int]:
    return {
        (r.org, r.metric): r.total
        for r in chargeback_rows(period, period, db_path=db, read_only=True)
    }


def test_organizations_sharing_a_slug_are_billed_apart(db_path: Path) -> None:
    _upload(db_path, "acme", "r-a", 10, month=1)
    _upload(db_path, "globex", "r-g", 30, month=1)
    expected = {
        ("acme", "capsules_created"): 1,
        ("acme", "bytes_stored"): 10,
        ("globex", "capsules_created"): 1,
        ("globex", "bytes_stored"): 30,
    }
    assert _billed(db_path, "2026-01") == expected  # from the counters

    _upload(db_path, "acme", "r-feb", 1, month=2)  # finalizes January
    assert _billed(db_path, "2026-01") == expected

    _upload(db_path, "acme", "r-sep", 1, month=9)  # prunes January's ledger rows
    assert _billed(db_path, "2026-01") == expected
    shown = usage.usage_for_period("2026-01", db_path=db_path)
    assert [(row["org"], row["metrics"]["bytes_stored"]) for row in shown] == [
        ("acme", 10),
        ("globex", 30),
    ]


def test_a_bound_key_is_metered_to_its_owners_organization(db_path: Path) -> None:
    workspace_store.ensure_default(db_path=db_path)
    acme = workspace_store.create_org("acme", "Acme", "t", db_path=db_path)
    globex = workspace_store.create_org("globex", "Globex", "t", db_path=db_path)
    workspace_store.create_workspace(acme["id"], "dev", "Dev", "t", db_path=db_path)
    theirs = workspace_store.create_workspace(globex["id"], "dev", "Dev", "t", db_path=db_path)
    workspace_store.add_membership(
        "bob@x", "workspace", theirs["id"], "writer", "t", db_path=db_path
    )

    def org_of(subject: str) -> str:
        auth = AuthContext(subject=subject, roles=["writer"], workspace="dev")
        return usage.resolve_attribution(auth, db_path).org

    assert org_of("bob@x") == "globex"
    assert org_of("nobody@x") == "acme"  # no membership: the first by slug


def _shared_dev(db: Path) -> None:
    """``acme`` and ``globex`` with a ``dev`` each; bob writes in globex's."""
    workspace_store.ensure_default(db_path=db)
    acme = workspace_store.create_org("acme", "Acme", "t", db_path=db)
    globex = workspace_store.create_org("globex", "Globex", "t", db_path=db)
    workspace_store.create_workspace(acme["id"], "dev", "Dev", "t", db_path=db)
    theirs = workspace_store.create_workspace(globex["id"], "dev", "Dev", "t", db_path=db)
    workspace_store.add_membership("bob@x", "workspace", theirs["id"], "writer", "t", db_path=db)


def test_an_upload_is_held_to_the_uploaders_organization_alone(db_path: Path) -> None:
    _shared_dev(db_path)
    asked: list[str] = []

    class Budgets:
        def check(self, org: str) -> QuotaDecision:
            asked.append(org)
            return QuotaDecision(outcome="ok")

    auth = AuthContext(subject="bob@x", roles=["writer"], workspace="dev")
    request = SimpleNamespace(
        state=SimpleNamespace(auth=auth),
        app=SimpleNamespace(state=SimpleNamespace(config=ServerConfig(db_path=str(db_path)))),
    )

    _collect_decisions(request, None, None, Budgets())  # type: ignore[arg-type]

    assert asked == ["globex"]


def test_organization_budgets_count_their_own_uploads_to_a_shared_slug(db_path: Path) -> None:
    _shared_dev(db_path)

    def totals() -> list[tuple[int, int]]:
        return [usage.org_all_time_totals(o, db_path=db_path) for o in ("acme", "globex")]

    _upload(db_path, "acme", "r-a", 10, month=1)
    _upload(db_path, "globex", "r-g", 30, month=1)
    assert totals() == [(1, 10), (1, 30)]  # from the counters

    _upload(db_path, "globex", "r-sep", 5, month=9)  # finalizes and prunes January
    assert totals() == [(1, 10), (2, 35)]

    usage.record_capsule_delete(
        run_id="r-g", actor="t", db_path=db_path,
        now=datetime(2026, 9, 20, tzinfo=timezone.utc),
    )
    assert totals() == [(1, 10), (1, 5)]
