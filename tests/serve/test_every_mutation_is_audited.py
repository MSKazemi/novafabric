"""Every mutating route of ``nova serve`` writes an audit record, or says why it does not.

A new ``POST``, ``PUT``, ``PATCH`` or ``DELETE`` route fails here until it either carries
``mutation_audit``'s decorator or has one entry below:

* ``WRITES_ITS_OWN``: the handler appends to the dashboard audit log itself. The entry is
  the call its source must still hold. The route also carries ``record_refusal``, for a
  refusal or failure the handler leaves without a record, and has a case in
  ``test_refusals_are_audited.py``.
* ``SIGNS_IN``: the public sign-in routes. They have no credential to name before they
  check one, so ``record_refusal`` cannot wrap them; the session store writes their
  records (``test_sign_in_audit_and_limit.py``). The entry is the call into the store.
* ``HASH_CHAINED``: recorded in the hash-chained audit log instead, with where.
* ``NOT_RECORDED``: no record, with the reason.
"""

from __future__ import annotations

import inspect
import tempfile
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("uvicorn")

from fastapi import FastAPI  # noqa: E402
from server.test_routes_have_an_interface import (  # noqa: E402
    _app_nova_serve_starts,
    _serve_app,
)

from novafabric._route_params import plain_template  # noqa: E402

_APPEND = "audit.append("

WRITES_ITS_OWN = {
    "POST /api/admin/rebuild-metadata-db": "write_record(",
    "POST /api/admin/roles": _APPEND,
    "DELETE /api/admin/roles/{subject}/{role}": _APPEND,
    "POST /api/admin/tokens": _APPEND,
    "DELETE /api/admin/tokens/{fingerprint}": _APPEND,
    "POST /api/assets": _APPEND,
    "POST /api/assets/register-from-yaml": _APPEND,
    "POST /api/assets/{asset_id}/approve": _APPEND,
    "POST /api/assets/{asset_id}/eval": "eval_asset_endpoint)",
    "POST /api/assets/{asset_id}/promote": "promote_asset_endpoint)",
    "POST /api/assets/{name}/rollback": _APPEND,
    "DELETE /api/assets/{name}/{version}": _APPEND,
    "POST /api/assets/{name}/{version}/eval": _APPEND,
    "POST /api/assets/{name}/{version}/promote": _APPEND,
    "POST /api/compliance/erasure/request": _APPEND,
    "POST /api/compliance/export/{kind}": "audit_log(",
    "POST /api/dashboards/apply": "_audit(",
    "POST /api/evidence/cart/export": "_export",
    "POST /api/evidence/{run_id}": _APPEND,
    "POST /api/incidents": "_audit_incident(",
    "POST /api/incidents/{incident_id}/transition": "_audit_incident(",
    "DELETE /api/runs/{run_id}": "_delete_run",
    "POST /api/runs/{run_id}/export-system-card": _APPEND,
    "POST /api/runs/{run_id}/redact": _APPEND,
    "POST /api/runs/{run_id}/replay/dry-run": _APPEND,
    "POST /api/runs/{run_id}/replay/exact": _APPEND,
    "POST /api/runs/{run_id}/replay/forensic": _APPEND,
    "POST /api/runs/{run_id}/replay/semantic": _APPEND,
    "POST /api/runs/{run_id}/scores": _APPEND,
    "POST /api/seal/{capsule_id}/bypass": "_record_bypass_attempt(",
    "POST /api/topology/credential": _APPEND,
    "POST /api/views": "audit_append(",
    "DELETE /api/views/{view_id}": "audit_append(",
}

SIGNS_IN = {
    "POST /api/session": "sessions.open(",
    "DELETE /api/session": "sessions.end(",
}

HASH_CHAINED = {
    "POST /api/holds": "a legal hold is recorded by the retention store",
    "POST /api/holds/{hold_id}/release": "a release is recorded by the retention store",
    "POST /api/compliance/pii/erase": "an erasure is recorded by the erasure audit",
}

_READS = "reads and answers; it stores nothing"
_CHECK = "checks and answers; it stores nothing"

NOT_RECORDED = {
    "POST /api/compliance/audit/report": _READS,
    "POST /api/compliance/audit/verify": _CHECK,
    "POST /api/console/read/annotate-queue-list": _READS,
    "POST /api/console/read/eval-score-config-list": _READS,
    "POST /api/console/read/label-get": _READS,
    "POST /api/console/read/label-history": _READS,
    "POST /api/console/read/label-list": _READS,
    "POST /api/console/read/label-status": _READS,
    "POST /api/console/read/pricing-show": _READS,
    "POST /api/console/read/prompt-diff": _READS,
    "POST /api/console/read/prompt-get": _READS,
    "POST /api/console/read/prompt-history": _READS,
    "POST /api/console/read/session-list": _READS,
    "POST /api/console/read/view-list": _READS,
    "POST /api/console/read/consent-verify": _READS,
    "POST /api/console/read/hitl-context-verify": _READS,
    "POST /api/console/read/model-chain-verify": _READS,
    "POST /api/console/read/embodied-trajectory-verify": _READS,
    "POST /api/console/read/science-lab-verify": _READS,
    "POST /api/console/read/science-receipt-verify": _READS,
    "POST /api/console/read/science-instrument-show": _READS,
    "POST /api/console/read/science-lab-show": _READS,
    "POST /api/console/read/embodied-odd-show": _READS,
    "POST /api/console/read/embodied-sim2real-show": _READS,
    "POST /api/console/read/embodied-sim2real-verify": _READS,
    "POST /api/console/read/embodied-teleop-list": _READS,
    "POST /api/console/read/embodied-timing-show": _READS,
    "POST /api/console/read/safety-control-show": _READS,
    "POST /api/console/read/safety-signal-list": _READS,
    "POST /api/console/read/safety-tripwire-list": _READS,
    "POST /api/console/read/search": _READS,
    "POST /api/console/read/session-show": _READS,
    "POST /api/console/read/view-show": _READS,
    "POST /api/console/read/trend": _READS,
    "POST /api/console/read/mcp-card-show": _READS,
    "POST /api/console/read/annotate-queue-show": _READS,
    "POST /api/console/read/comment-list": _READS,
    "POST /api/console/read/eval-score-list": _READS,
    "POST /api/console/read/experiment-list": _READS,
    "POST /api/console/read/experiment-show": _READS,
    "POST /api/console/read/experiment-compare": _READS,
    "POST /api/console/read/jobs-list": _READS,
    "POST /api/console/read/jobs-status": _READS,
    "POST /api/console/read/preservation-reseal-verify": _READS,
    "POST /api/console/read/preservation-ltv-verify": _READS,
    "POST /api/console/read/trust-path-verify": _READS,
    "POST /api/console/read/ledger-status": _READS,
    "POST /api/console/read/pii-status": _READS,
    "POST /api/console/read/retention-status": _READS,
    "POST /api/console/read/retention-plan": _READS,
    "POST /api/console/read/retention-explain": _READS,
    "POST /api/console/read/capture-ui-show": _READS,
    "POST /api/console/read/capture-ui-verify": _READS,
    "POST /api/console/read/media-list": _READS,
    "POST /api/console/read/provenance-show": _READS,
    "POST /api/console/read/provenance-verify": _READS,
    "POST /api/console/read/provenance-watermark-show": _READS,
    "POST /api/console/read/memory-trace": _READS,
    "POST /api/console/read/aibom-validate": _READS,
    "POST /api/console/read/eval-card-show": _READS,
    "POST /api/console/read/eval-card-verify": _READS,
    "POST /api/console/read/eval-score-config-get": _READS,
    "POST /api/console/read/eval-score-config-show": _READS,
    "POST /api/console/read/prompt-list": _READS,
    "POST /api/console/read/insights": _READS,
    "POST /api/console/read/energy-verify": _READS,
    "POST /api/console/read/kg-audit": _READS,
    "POST /api/console/read/kg-query": _READS,
    "POST /api/console/read/ledger-verify": _READS,
    "POST /api/cost/attribute": _READS,
    "POST /api/cost/fairness": _READS,
    "POST /api/cost/usage-breakdown": _READS,
    "POST /api/dashboards/validate": _CHECK,
    "POST /api/eval/compare": _READS,
    "POST /api/eval/run": "answers with the result of the suite and does not save it",
    "POST /api/evidence/cart/preview": _READS,
    "POST /api/evidence/{bundle_id}/verify": _CHECK,
    "POST /api/evidence/{run_id}/bind": _READS,
    "POST /api/governance/classify-manual": _READS,
    "POST /api/kg/attack-path": _READS,
    "POST /api/kg/blast-radius": _READS,
    "POST /api/kg/detect": _READS,
    "POST /api/mcp/risk-report": _READS,
    "POST /api/mcp/scan": _READS,
    "POST /api/query": _READS,
    "POST /api/runs/{run_id}/validate": _CHECK,
    "POST /api/runs/{run_id}/validate-distributed": _CHECK,
    "POST /api/runs/{run_id}/verify": _CHECK,
    "POST /api/seal/sigstore/verify": _CHECK,
    "POST /api/seal/{capsule_id}/verify": _CHECK,
    "POST /api/validate-spec": _CHECK,
    "POST /api/policy/check": "evaluates a policy and stores nothing; a refusal is recorded",
    "POST /api/policy/test": "evaluates a policy and stores nothing; a refusal is recorded",
    "POST /api/policy/capture-level": "changes nothing: it answers with the setting to apply",
    "POST /api/db/upgrade": "changes nothing: it always answers 501",
    "POST /api/admin/flush-jwks-cache": "changes nothing: nova serve holds no JWKS cache",
    "POST /api/otlp/v1/logs": (
        "collector ingest, not a dashboard action; a record is written only when the "
        "server is set to store bodies"
    ),
    "POST /api/otlp/v1/traces": (
        "collector ingest, not a dashboard action; a record is written only when the "
        "server is set to store content"
    ),
    "POST /api/stream-ticket": "a 30 s ticket to read a live stream",
    "POST /api/evidence/{bundle_id}/download-ticket": "a 60 s ticket to read one bundle",
}

_LISTS = (WRITES_ITS_OWN, SIGNS_IN, HASH_CHAINED, NOT_RECORDED)


_MUTATING = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def _mutating(
    routes: list[Any], prefix: str = "", methods: frozenset[str] = _MUTATING
) -> Iterator[tuple[str, Callable[..., Any]]]:
    for route in routes:
        if hasattr(route, "original_router"):  # FastAPI >= 0.141: a lazy include
            included = getattr(route.include_context, "prefix", "") or ""
            yield from _mutating(route.original_router.routes, prefix + included, methods)
        elif getattr(route, "methods", None):
            for method in route.methods & methods:
                yield plain_template(f"{method} {prefix}{route.path}"), route.endpoint
        elif getattr(route, "routes", None):
            yield from _mutating(route.routes, prefix + getattr(route, "path", ""), methods)


def _routes_of(*apps: FastAPI) -> dict[str, Callable[..., Any]]:
    return {name: endpoint for app in apps for name, endpoint in _mutating(app.router.routes)}


def _serve_routes() -> dict[str, Callable[..., Any]]:
    with tempfile.TemporaryDirectory() as temporary:
        home = Path(temporary)
        return _routes_of(_app_nova_serve_starts(home), _serve_app(home, settings_on=True))


def _assert_accounted_for(routes: dict[str, Callable[..., Any]]) -> None:
    listed = {name for table in _LISTS for name in table}
    decorated = {n for n, e in routes.items() if getattr(e, "__audit_action__", None)}
    silent = sorted(set(routes) - listed - decorated)
    assert not silent, (
        f"{len(silent)} mutating route(s) have no audit record and no stated reason: {silent}. "
        f"Decorate each with mutation_audit, or add it to a table in {Path(__file__).name}."
    )
    twice = sorted(
        name
        for name in routes
        if sum(name in table for table in _LISTS) + (name in decorated) > 1
    )
    assert not twice, f"listed or recorded twice: {twice}"


def test_every_mutating_route_is_recorded_or_says_why_not() -> None:
    routes = _serve_routes()
    _assert_accounted_for(routes)
    stale = sorted({name for table in _LISTS for name in table} - set(routes))
    assert not stale, f"no such mutating route: {stale}"
    lost = sorted(
        name
        for name, call in (WRITES_ITS_OWN | SIGNS_IN).items()
        if call not in inspect.getsource(routes[name])
    )
    assert not lost, f"the handler no longer holds its audit call: {lost}"
    open_ = sorted(
        name
        for name in WRITES_ITS_OWN
        if not getattr(routes[name], "__audit_backstop__", False)
    )
    assert not open_, f"a refusal of these routes may go unrecorded: add record_refusal: {open_}"


def _can_say_its_record_was_lost(endpoint: Callable[..., Any]) -> bool:
    if hasattr(endpoint, "__audit_action__") or hasattr(endpoint, "__audit_backstop__"):
        return True
    source = inspect.getsource(inspect.unwrap(endpoint))
    return "audit_recorded" in source or "unrecorded(" in source


def test_only_a_route_the_console_reads_can_say_its_record_was_lost() -> None:
    """The console looks for ``audit_recorded: false`` on every answer except a GET's
    (``ui/dashboard/src/lib/sendRequest.ts``), so a GET that could say it goes unheard."""
    with tempfile.TemporaryDirectory() as temporary:
        home = Path(temporary)
        app = _serve_app(home, settings_on=True)
        reads = dict(_mutating(app.router.routes, methods=frozenset({"GET", "HEAD"})))
        writes = _routes_of(app)
    assert any(map(_can_say_its_record_was_lost, writes.values())), "the check finds nothing"
    unheard = sorted(n for n, e in reads.items() if _can_say_its_record_was_lost(e))
    assert reads and not unheard, f"the console does not warn for: {unheard}"


def test_the_dashboard_guide_names_every_recorded_action() -> None:
    guide = (Path(__file__).parents[2] / "docs" / "dashboard.md").read_text(encoding="utf-8")
    listed = guide.split("\n### What is recorded\n", 1)[1].split("\n## ", 1)[0]
    actions = {getattr(e, "__audit_action__", "") for e in _serve_routes().values()} - {""}
    unnamed = sorted(a for a in actions if f"`{a}`" not in listed)
    assert not unnamed, f"docs/dashboard.md does not say these are recorded: {unnamed}"


def test_the_guard_fails_on_a_new_silent_route() -> None:
    app = FastAPI()
    app.add_api_route("/guard-probe", lambda: None, methods=["PUT"])
    with pytest.raises(AssertionError, match="PUT /guard-probe"):
        _assert_accounted_for(_routes_of(app))
