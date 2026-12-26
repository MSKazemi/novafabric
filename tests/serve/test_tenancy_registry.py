"""ADR-0229 D1 — the tenancy declaration is checked against real schema.

The point of these tests is that they can **disagree with the table**. ADR-0229's
own Consequences name declaration drift as the risk ("the declaration must be
asserted in tests against actual schema, not merely written down"), so a test
that read ``STORE_TENANCY`` back and asserted it equalled itself would be
vacuous — and this repository has shipped exactly that shape before.

So each store's module is read, and the claim is checked against its contents:
an ``aware`` store must really carry its discriminator; an ``unsafe`` store must
really carry none.
"""

from __future__ import annotations

import importlib
import inspect
import json
import re
import sqlite3
import sys
import types
from contextlib import closing
from pathlib import Path

import pytest

from novafabric.serve.tenancy import (
    ENV_TENANCY_MODE,
    STORE_TENANCY,
    MultiTenancyUnavailableError,
    TenancyClass,
    TenancyMode,
    assert_multi_tenant_ready,
    blocking_stores,
    select_tenant,
    tenancy_mode,
    tenancy_posture,
)

#: Tokens that indicate a store filters rows/objects by tenant. Deliberately
#: excludes the ADR-0243 per-tenant KEK vocabulary: that is tenancy of key
#: material, and a store can hold per-tenant keys while being entirely unable to
#: answer "show me only tenant X's rows". Conflating the two would have
#: misclassified object_capsule_store for the right word and the wrong reason.
_SCOPING_TOKENS = ("tenant_id", "tenant ", "tenant\t", "<tenant>", "{tenant}", "TENANT_SCOPED")
_KEK_TOKENS = ("TenantKeyRegistry", "TENANT_KEK", "tenant_keys", "per-tenant KEK")

#: Unsafe stores whose module names a tenant although no lookup is scoped by one. Each
#: has a test of its own below, which fails if the tenant starts to separate anything.
_TENANT_NAMED_NOT_SCOPED = {
    "capsule_tombstones", "cost_summary_read", "dek_store", "event_spool",
    "metadata_run_delete", "object_store_files", "replay_jobs", "workspace_store",
}


def _module_source(dotted: str) -> str:
    module = importlib.import_module(dotted)
    return Path(inspect.getfile(module)).read_text(encoding="utf-8")


def _scoping_hits(source: str) -> list[str]:
    """Lines that evidence row/object scoping, with KEK-only lines removed."""
    hits = []
    for line in source.splitlines():
        if not any(tok in line for tok in _SCOPING_TOKENS):
            continue
        if any(tok in line for tok in _KEK_TOKENS):
            continue
        hits.append(line.strip())
    return hits


@pytest.mark.parametrize("name", sorted(STORE_TENANCY))
def test_every_declaration_names_an_importable_module(name: str) -> None:
    decl = STORE_TENANCY[name]
    assert _module_source(decl.module), f"{name}: {decl.module} has no source"


@pytest.mark.parametrize(
    "name", sorted(n for n, d in STORE_TENANCY.items() if d.tenancy is TenancyClass.aware)
)
def test_an_aware_store_really_carries_its_discriminator(name: str) -> None:
    """`aware` is a claim about the schema, and the schema is what is checked."""
    decl = STORE_TENANCY[name]
    assert decl.discriminator is not None, f"{name}: declared aware with no discriminator"
    source = _module_source(decl.module)
    # The discriminator may be written as a template (capsules/{tenant}); check
    # its literal stem so the assertion tracks the real key format.
    stem = decl.discriminator.split("{")[0].rstrip("/") or decl.discriminator
    assert stem in source, (
        f"{name} is declared tenant-aware with discriminator {decl.discriminator!r}, "
        f"but {decl.module} does not contain {stem!r} — the declaration has drifted "
        "from the store."
    )


@pytest.mark.parametrize(
    "name",
    sorted(
        n
        for n, d in STORE_TENANCY.items()
        if d.tenancy is TenancyClass.unsafe and n not in _TENANT_NAMED_NOT_SCOPED
    ),
)
def test_an_unsafe_store_really_has_no_scoping_discriminator(name: str) -> None:
    """The converse claim, and the one that actually protects anybody.

    If a store declared ``unsafe`` grows a tenant column, this fails and the
    declaration gets promoted — rather than the store quietly becoming scopeable
    while the dashboard keeps refusing to use it.
    """
    decl = STORE_TENANCY[name]
    assert decl.discriminator is None, f"{name}: unsafe stores have no discriminator"
    hits = _scoping_hits(_module_source(decl.module))
    assert not hits, (
        f"{name} is declared tenant-unsafe, but {decl.module} appears to carry a tenant "
        f"discriminator: {hits[:3]}. Promote it to `aware` (and scope the reads) or "
        "correct the evidence."
    )


@pytest.mark.parametrize("name", sorted(STORE_TENANCY))
def test_unsafe_stores_carry_an_operator_readable_reason(name: str) -> None:
    """D2's whole value is the reason; an unavailable panel with no why is noise."""
    decl = STORE_TENANCY[name]
    if decl.tenancy is TenancyClass.unsafe:
        assert decl.reason, f"{name}: unsafe with no reason"
        assert len(decl.reason) > 40, f"{name}: reason is too thin to act on"
    else:
        assert decl.reason is None, f"{name}: only unsafe stores carry a refusal reason"


def test_the_registry_has_not_collapsed_to_one_class() -> None:
    """A registry of one class would pass every test above."""
    classes = {decl.tenancy for decl in STORE_TENANCY.values()}
    assert classes == set(TenancyClass)


def test_an_agnostic_store_has_a_test_that_shows_why() -> None:
    """``agnostic`` does not block multi-tenant mode, so each one needs its own proof below."""
    agnostic = {n for n, d in STORE_TENANCY.items() if d.tenancy is TenancyClass.agnostic}
    assert agnostic == {"collector_health", "server_config", "tsa_nonce_store"}


def test_the_nonce_store_keeps_nothing_of_a_caller(tmp_path: Path) -> None:
    """A random number and a time: no capsule, run or subject to tell tenants apart by."""
    from novafabric.trust.novaseal.nonce_store import NonceStore

    NonceStore(tmp_path / "tsa_nonces.db").record_nonce(7)

    with closing(sqlite3.connect(tmp_path / "tsa_nonces.db")) as conn:
        columns = [row[1] for row in conn.execute("PRAGMA table_info(nonces)")]
    assert columns == ["nonce", "seen_at"]


def test_the_server_card_answers_nothing_of_a_caller(tmp_path: Path) -> None:
    """The card picks the auth type and the issuer out of the file, and nothing else."""
    from novafabric.mcp.servercard import live_server_card, server_card_record

    config = tmp_path / "server.yaml"
    config.write_text(
        "oidc:\n  issuer_url: https://id.example.com\n  audience: blue-tenant\n",
        encoding="utf-8",
    )

    card = server_card_record(live_server_card(None, config))

    assert card["auth"] == {"type": "oidc", "issuer": "https://id.example.com"}
    assert "blue-tenant" not in json.dumps(card)


def test_the_collector_status_answers_nothing_of_a_caller(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The route picks process figures out of the file, whatever else the file holds."""
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from novafabric.serve.app import create_app

    health = tmp_path / "collector-health.json"
    health.write_text(
        json.dumps({"spool_lag": 3, "run_id": "blue-run", "last_heartbeat": "2026-01-01T00:00:00Z"})
    )
    monkeypatch.setenv("NOVA_COLLECTOR_HEALTH_FILE", str(health))
    capsules = tmp_path / "runs"
    capsules.mkdir()
    token = "collector-token-0123456789abcdef"
    app = create_app(token=token, capsule_dir=capsules, db_path=tmp_path / "registry.db")

    with TestClient(app) as client:
        response = client.get(
            "/api/infra/collector",
            headers={"host": "127.0.0.1:4321", "Authorization": f"Bearer {token}"},
        )

    assert response.json()["spool_lag"] == 3
    assert "blue-run" not in response.text


def test_log_records_of_two_senders_share_one_file(tmp_path: Path) -> None:
    """The file is named by the run id the sender states, and by nothing about the sender."""
    from novafabric.otel.logs_ingest import ingest_otlp_logs_body

    for service in ("blue", "green"):
        record = {
            "attributes": [{"key": "novafabric.run_id", "value": {"stringValue": "run-1"}}]
        }
        resource = {"attributes": [{"key": "service.name", "value": {"stringValue": service}}]}
        body = {"resourceLogs": [{"resource": resource, "scopeLogs": [{"logRecords": [record]}]}]}
        ingest_otlp_logs_body(
            json.dumps(body).encode(), "application/json", store_dir=tmp_path / "logs"
        )

    (stream,) = (tmp_path / "logs").rglob("*.jsonl")
    services = [json.loads(line)["service_name"] for line in stream.read_text().splitlines()]
    assert services == ["blue", "green"]


# ---------------------------------------------------------------------------
# D2 — refuse the deployment, do not serve it unscoped
# ---------------------------------------------------------------------------


def test_single_tenant_is_the_default_and_never_refuses() -> None:
    assert tenancy_mode({}) is TenancyMode.single
    assert_multi_tenant_ready({})  # must not raise


@pytest.mark.parametrize("value", ["", "single", "SINGLE", "typo", "1", "true"])
def test_only_the_exact_multi_value_opts_in(value: str) -> None:
    """A typo must resolve to the restrictive mode, which is also today's behaviour."""
    assert tenancy_mode({ENV_TENANCY_MODE: value}) is TenancyMode.single
    assert_multi_tenant_ready({ENV_TENANCY_MODE: value})


def test_multi_tenant_is_refused_while_a_store_is_unsafe() -> None:
    with pytest.raises(MultiTenancyUnavailableError) as excinfo:
        assert_multi_tenant_ready({ENV_TENANCY_MODE: "multi"})
    message = str(excinfo.value)
    for name in blocking_stores():
        assert name in message, f"{name} blocks multi-tenant mode but is not named"
    assert "would return one tenant's evidence to another" in message


def test_the_refusal_names_runs_cache_not_only_the_obvious_two() -> None:
    """The reason this slice refuses at startup rather than per endpoint.

    Per-endpoint 503 would refuse the KG and lineage panels and go on serving
    `/api/runs` — backed by the equally unsafe runs index — which would read as
    "the rest is scoped". If runs_cache ever leaves this list, revisit D2.
    """
    assert "runs_cache" in blocking_stores()
    assert {"knowledge_graph", "lineage_store"} <= set(blocking_stores())


@pytest.mark.parametrize(
    "name",
    [
        # Both behind /api/alerts/recent and /api/reports/alert-digest.
        "audit_log",
        "events_log",
        # Each returned by a route of its own.
        "asset_registry",
        "dashboard_audit_log",
        "dashboards",
        "erasure_queue",
        "hold_ledger",
        "incident_store",
        "issued_tokens",
        "kg_alias_table",
        "kg_review_queue",
        "redaction_subject_index",
        "saved_views",
        "tool_permission_index",
        "topology_store",
        "api_key_store",
        "evidence_bundle_dir",
        "promotion_bundle_store",
        "promotion_policy_store",
        "score_store",
        "asset_labels",
        "protected_labels",
        "annotation_queues",
        "score_configs",
        "price_catalog",
        "sessions",
        "experiment_store",
        "capsule_dir",
        "sigstore_bundle_store",
        "backup_sets",
        "content_index",
        "dek_store",
        "kg_ingest_tracker",
        "offline_token_audit",
        "otlp_resend_index",
        "query_row_cache",
        "ratchet_state",
        "replay_jobs",
        "replay_results",
        "role_assignments",
        "s3_capsule_store",
        "scim_store",
        "seal_log",
        "token_revocations",
        "usage_ledger",
        "webhook_store",
        "workspace_store",
        "worm_locks",
        "object_store_files",
        "export_dir",
        "otlp_log_store",
        "topology_snapshots",
    ],
)
def test_the_refusal_names_every_other_store_the_routes_read(name: str) -> None:
    """A store left out of the registry is one an operator is never told about."""
    assert name in blocking_stores()
    with pytest.raises(MultiTenancyUnavailableError, match=f"- {name}: "):
        assert_multi_tenant_ready({ENV_TENANCY_MODE: "multi"})


@pytest.mark.parametrize(
    ("name", "column"),
    [
        ("api_key_store", "workspace"),
        ("promotion_policy_store", "namespace"),
        ("usage_ledger", "workspace"),
        ("webhook_store", "workspace"),
        ("dek_store", "tenant_id"),
        ("replay_jobs", "tenant_id"),
    ],
)
def test_a_column_that_is_not_the_tenant_is_given_as_the_reason(name: str, column: str) -> None:
    """A column the server does not filter by tenant on does not make a store aware."""
    decl = STORE_TENANCY[name]
    assert decl.tenancy is TenancyClass.unsafe
    assert column in _module_source(decl.module), f"{name} no longer has a {column}"
    assert decl.reason and column in decl.reason


def test_a_subject_key_is_shared_between_tenants(tmp_path: Path) -> None:
    """The column is written and no lookup reads by it, so it separates nothing."""
    from novafabric.pii.dek.store import DEKStore

    store = DEKStore(tmp_path / "dek.db")
    first = store.get_or_create_dek("subject-1", tenant_id="blue")
    second = store.get_or_create_dek("subject-1", tenant_id="green")

    assert (second.tenant_id, second.dek_hex) == ("blue", first.dek_hex)


def test_the_manifest_chain_read_takes_no_tenant(monkeypatch: pytest.MonkeyPatch) -> None:
    """One request lists the chains of every tenant in the store."""
    from novafabric.object_capsule_store.backend_router import InMemoryWormAdapter
    from novafabric.object_capsule_store.manifest_chain import ManifestChainWriter
    from novafabric.serve import object_store_view

    adapter = InMemoryWormAdapter()
    for tenant in ("blue", "green"):
        ManifestChainWriter(adapter).append(tenant, f"{tenant}-run", "capsules/x", "0" * 64)
    monkeypatch.setenv("NOVA_OCS_BACKEND", "s3")
    monkeypatch.setattr(object_store_view, "make_adapter", lambda backend, **_: adapter)

    entries = object_store_view.read_manifest_chain(10)["entries"]

    assert {entry["tenant"] for entry in entries} == {"blue", "green"}
    reason = STORE_TENANCY["object_store_files"].reason or ""
    for route in ("manifest-chain", "storage/stats", "rebuild-metadata-db"):
        assert route in reason


def test_the_replay_routes_never_name_a_tenant() -> None:
    """The job table has the column; the only route module that uses it sets none."""
    assert "tenant" not in _module_source("novafabric.server.routes.replays")


def test_no_workspace_table_has_a_tenant_column() -> None:
    source = _module_source("novafabric.server.workspace_store")
    tables = re.findall(r"CREATE TABLE IF NOT EXISTS .*?\n\)", source, re.DOTALL)

    assert len(tables) >= 4, "the table definitions were not found"
    assert not [t for t in tables if "tenant" in t]


# ---------------------------------------------------------------------------
# Shared stores with no SQL table of their own, and reads and deletes that skip the
# tenant of an aware store. The store guard finds none of these, so they are named here.
# ---------------------------------------------------------------------------

_DECLARED_BY_HAND = (
    "bypass_notify_file",
    "capsule_tombstones",
    "content_digest_key",
    "cost_summary_read",
    "device_codes",
    "erasure_receipts",
    "event_spool",
    "evidence_export_records",
    "ingest_spool",
    "janusgraph_lineage",
    "kuzu_lineage",
    "metadata_run_delete",
    "postgres_lineage",
    "replay_events",
    "server_capsule_store",
    "signing_keys",
    "webhook_delivery_queue",
)


@pytest.mark.parametrize("name", _DECLARED_BY_HAND)
def test_a_shared_store_without_a_table_blocks_multi_tenant_mode(name: str) -> None:
    assert name in blocking_stores()
    assert f"  - {name}: " in str(MultiTenancyUnavailableError(blocking_stores()))
    posture = tenancy_posture({})
    assert posture["stores"][name]["tenancy"] == "unsafe"
    assert name in posture["blocking"]


def test_a_local_run_delete_takes_the_rows_of_every_tenant(tmp_path: Path) -> None:
    from novafabric.metadata_store.sqlite import remove_run_rows

    with closing(sqlite3.connect(tmp_path / "metadata.db")) as conn:
        conn.execute("CREATE TABLE runs (tenant_id TEXT, run_id TEXT)")
        conn.executemany("INSERT INTO runs VALUES (?, 'r1')", [("blue",), ("green",)])

        remove_run_rows(conn, "r1")

        assert conn.execute("SELECT count(*) FROM runs").fetchone() == (0,)


def test_the_tombstone_folders_are_chosen_without_a_tenant(tmp_path: Path) -> None:
    from novafabric.server.capsule_delete import _tombstone_dirs

    assert list(inspect.signature(_tombstone_dirs).parameters) == ["capsule_dir"]
    sibling, inside = _tombstone_dirs(tmp_path / "capsules")
    assert sibling.parent == tmp_path
    assert inside.is_relative_to(tmp_path / "capsules")


def test_uploads_of_every_tenant_are_spooled_into_one_folder(tmp_path: Path) -> None:
    """The folder is named from the capsule root alone, and takes each upload in full."""
    pytest.importorskip("fastapi")
    from novafabric.server.capsule_store import FilesystemCapsuleStore
    from novafabric.server.ingest import SPOOL_DIR_NAME

    assert FilesystemCapsuleStore(tmp_path).staging_dir == tmp_path / SPOOL_DIR_NAME
    assert STORE_TENANCY["ingest_spool"].module == "novafabric.server.ingest"


def test_the_spool_is_checked_as_one_folder_for_every_tenant(tmp_path: Path) -> None:
    """Events carry a tenant, and what a delete reports about the spool does not read it."""
    from novafabric.retention.derived import _spool_holds_events

    assert list(inspect.signature(_spool_holds_events).parameters) == ["directory"]
    (tmp_path / "segment.jsonl").write_text('{"tenant_id": "blue"}\n', encoding="utf-8")
    assert _spool_holds_events(tmp_path)


def test_the_cost_summary_reads_a_run_without_a_tenant(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """``cost_events`` has a tenant column, and this route does not select by it."""
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from novafabric.cost import clickhouse_store
    from novafabric.serve.app import create_app

    queries: list[str] = []

    class _Client:
        def query(self, sql: str, parameters: object = None) -> object:
            queries.append(sql)
            return types.SimpleNamespace(result_rows=[])

    fake = types.ModuleType("clickhouse_connect")
    fake.get_client = lambda **_: _Client()  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "clickhouse_connect", fake)
    monkeypatch.setattr(clickhouse_store, "require_clickhouse_connect", lambda: None)
    monkeypatch.delenv(ENV_TENANCY_MODE, raising=False)
    capsules = tmp_path / "runs"
    capsules.mkdir()
    token = "cost-token-0123456789abcdef"
    app = create_app(token=token, capsule_dir=capsules, static_mounted_by_caller=True)
    # Set after the app is built, so that it starts no background copy to the fake.
    monkeypatch.setenv("NOVA_CLICKHOUSE_URL", "http://localhost:8123/nova")

    reply = TestClient(app).get(
        "/api/runs/cost-summary",
        params={"run_ids": "r1"},
        headers={"host": "127.0.0.1:4321", "Authorization": f"Bearer {token}"},
    )

    assert reply.status_code == 200, reply.text
    asked = [sql for sql in queries if "cost_events" in sql]
    assert asked, "the route did not read cost_events"
    assert not [sql for sql in asked if "tenant" in sql]


# ---------------------------------------------------------------------------
# D2 — the app factory refuses too, not only the CLI
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("factory", ["novafabric.serve.app", "novafabric.serve"])
def test_create_app_refuses_multi_tenant_mode(
    factory: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An embedder that never goes through the CLI gets the same refusal."""
    pytest.importorskip("fastapi")
    create_app = importlib.import_module(factory).create_app
    monkeypatch.setenv(ENV_TENANCY_MODE, "multi")
    capsules = tmp_path / "runs"
    capsules.mkdir()

    with pytest.raises(MultiTenancyUnavailableError) as excinfo:
        create_app(token="tenancy-token-0123456789abcdef", capsule_dir=capsules)

    assert str(excinfo.value) == str(MultiTenancyUnavailableError(blocking_stores()))
    assert not list(capsules.iterdir()), "the refusal came after the app wrote something"


# ---------------------------------------------------------------------------
# D4 — a selector narrows, never widens
# ---------------------------------------------------------------------------


def test_an_unbound_credential_passes_the_request_through() -> None:
    """Single-tenant default: no set, no narrowing, no change in behaviour."""
    assert select_tenant(None, None) is None
    assert select_tenant("anything", None) == "anything"


def test_a_selector_inside_the_authorized_set_is_honoured() -> None:
    assert select_tenant("blue", frozenset({"blue", "green"})) == "blue"


def test_a_selector_outside_the_authorized_set_is_refused_not_ignored() -> None:
    """Silently ignoring it would leave the caller believing they had narrowed."""
    with pytest.raises(PermissionError, match="never widen"):
        select_tenant("red", frozenset({"blue", "green"}))


def test_a_single_tenant_credential_resolves_without_a_selector() -> None:
    assert select_tenant(None, frozenset({"blue"})) == "blue"


def test_a_multi_tenant_credential_without_a_selector_stays_unnarrowed() -> None:
    assert select_tenant(None, frozenset({"blue", "green"})) is None


def test_an_empty_authorized_set_selects_nothing() -> None:
    """An empty set is not "unrestricted" — that is what None means."""
    with pytest.raises(PermissionError, match="empty tenant set"):
        select_tenant("blue", frozenset())
    with pytest.raises(PermissionError, match="empty tenant set"):
        select_tenant(None, frozenset())


# ---------------------------------------------------------------------------
# Posture reporting
# ---------------------------------------------------------------------------


def test_posture_reports_every_store_in_both_modes() -> None:
    posture = tenancy_posture({})
    assert posture["mode"] == "single"
    assert posture["multi_tenant_ready"] is False
    assert set(posture["stores"]) == set(STORE_TENANCY)
    assert posture["blocking"] == list(blocking_stores())


def test_posture_is_honest_about_readiness_rather_than_about_the_mode() -> None:
    """Single-tenant mode is safe; it is not evidence that multi-tenant would be."""
    assert tenancy_posture({})["multi_tenant_ready"] is False


# ---------------------------------------------------------------------------
# The refusal and the posture, as behaviour rather than as a function call
# ---------------------------------------------------------------------------


def test_nova_serve_refuses_to_start_in_multi_tenant_mode(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The refusal must reach the operator through the CLI, not just the helper.

    Asserted end-to-end because the failure it prevents is silent: a server that
    has already bound a socket is one an operator will assume is correct.
    """
    pytest.importorskip("fastapi")
    from typer.testing import CliRunner

    from novafabric.cli.main import app as cli_app

    monkeypatch.setenv(ENV_TENANCY_MODE, "multi")
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path))

    # Stub the server so this test cannot start one. Without it, deleting the
    # refusal makes the CLI fall through to uvicorn.run and the test *hangs*
    # rather than failing — which is how it behaved the first time the guard was
    # red-green checked. A guard that hangs when its subject is removed is worse
    # than one that fails: the 300 s pytest-timeout eventually names it, four
    # minutes late, in the tier that is supposed to be fast.
    started: list[bool] = []

    def _refuse_to_serve(*_args: object, **_kwargs: object) -> None:
        started.append(True)

    import uvicorn

    monkeypatch.setattr(uvicorn, "run", _refuse_to_serve)

    result = CliRunner().invoke(
        cli_app, ["serve", "--experimental", "--capsule-dir", str(tmp_path)]
    )
    assert not started, "the CLI reached uvicorn.run despite multi-tenant being unavailable"
    assert result.exit_code == 2, result.output
    assert "multi-tenant" in result.output.lower()
    # It must name what to fix, not merely assert a posture.
    assert "runs_cache" in result.output or "runs" in result.output


def test_nova_serve_is_unaffected_when_the_variable_is_absent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """D5: single-tenant is the default and reaches the normal start path."""
    pytest.importorskip("fastapi")
    monkeypatch.delenv(ENV_TENANCY_MODE, raising=False)
    assert_multi_tenant_ready()  # must not raise


def test_doctor_reports_the_tenancy_posture(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """D1's stated benefit — the gaps become enumerated rather than implicit."""
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from novafabric.serve.app import create_app

    monkeypatch.delenv(ENV_TENANCY_MODE, raising=False)
    capsules = tmp_path / "runs"
    capsules.mkdir()
    token = "doctor-token-0123456789abcdef"
    app = create_app(token=token, capsule_dir=capsules, static_mounted_by_caller=True)
    with TestClient(app) as client:
        body = client.get(
            "/api/doctor", headers={"host": "127.0.0.1:4321", "Authorization": f"Bearer {token}"}
        ).json()

    checks = {check["name"]: check for check in body["checks"]}
    assert "tenancy_posture" in checks, "the posture must be visible in doctor output"
    check = checks["tenancy_posture"]
    assert check["ok"] is True, "single-tenant is a correct posture, not a failure"
    assert check["tenancy"]["multi_tenant_ready"] is False
    for name in blocking_stores():
        assert name in check["detail"], f"{name} is not named in the doctor detail"
