"""Guard: every `nova` CLI command carries an honest dashboard-parity class.

The dashboard ships a parity registry
(`ui/dashboard/src/components/dashboard/commands/commandParity.json`) classifying every
non-hidden CLI leaf command as one of:

- ``real-panel``  — a dashboard tab has a real panel backed by a server
  endpoint (the ``api`` value must appear in both ``ui/dashboard/src/lib/api.ts`` and
  ``src/novafabric/serve/``);
- ``builder-only`` — only the copy-only Commands-tab builder (ADR-0027
  Layer C) covers it — the honest default;
- ``cli-only``    — intentionally has no panel (process lifecycle, local
  filesystem, CI-oriented …) with a one-line ``reason``.

This test fails when a command is added or removed without updating the
registry, when a status value is invalid, or when a ``real-panel`` claim is no
longer backed by evidence — so the classification can only be upgraded with
proof (a ratchet, not a wish).

Seed / inspect missing entries with:
    uv run python ui/dashboard/scripts/gen-parity-skeleton.py
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

from novafabric.cli.introspect import command_paths
from novafabric.frontier_safety import IN_MISSION_BOUNDARY
from novafabric.trust.provenance._honesty import HONESTY_LINE

REPO_ROOT = Path(__file__).resolve().parents[2]
PARITY_JSON = (
    REPO_ROOT / "ui/dashboard/src/components/dashboard/commands/commandParity.json"
)
API_TS = REPO_ROOT / "ui/dashboard/src/lib/api.ts"
SERVE_DIR = REPO_ROOT / "src/novafabric/serve"
TAB_REGISTRY_TS = REPO_ROOT / "ui/dashboard/src/lib/tabRegistry.ts"

VALID_STATUSES = {"real-panel", "builder-only", "cli-only"}


def _cli_command_paths() -> set[str]:
    """Every runnable `nova …` command path (leaf commands, excluding hidden)."""
    return command_paths()


@lru_cache(maxsize=1)
def _parity() -> dict[str, dict[str, str]]:
    assert PARITY_JSON.is_file(), (
        f"{PARITY_JSON} is missing — seed it with "
        "`uv run python ui/dashboard/scripts/gen-parity-skeleton.py`."
    )
    data = json.loads(PARITY_JSON.read_text(encoding="utf-8"))
    assert isinstance(data, dict), "commandParity.json must be a JSON object"
    return data


@lru_cache(maxsize=1)
def _api_ts_text() -> str:
    return API_TS.read_text(encoding="utf-8")


@lru_cache(maxsize=1)
def _serve_text() -> str:
    return "\n".join(
        f.read_text(encoding="utf-8") for f in sorted(SERVE_DIR.rglob("*.py"))
    )


@lru_cache(maxsize=1)
def _dashboard_tab_ids() -> set[str]:
    """The entries of tabRegistry.ts are the source of truth for tab ids."""
    text = TAB_REGISTRY_TS.read_text(encoding="utf-8")
    return set(re.findall(r"^  \{ id: '([a-z0-9-]+)', label: '", text, flags=re.M))


def test_every_cli_command_is_classified() -> None:
    cli = _cli_command_paths()
    classified = set(_parity())

    missing = sorted(cli - classified)
    assert not missing, (
        f"{len(missing)} CLI command(s) have no parity classification: "
        f"{missing}. Add entries to {PARITY_JSON.name} "
        "(`uv run python ui/dashboard/scripts/gen-parity-skeleton.py` lists them; "
        '{"status": "builder-only"} is the honest default).'
    )


def test_no_stale_classifications() -> None:
    cli = _cli_command_paths()
    classified = set(_parity())

    stale = sorted(classified - cli)
    assert not stale, (
        f"{len(stale)} entr(y/ies) in {PARITY_JSON.name} no longer exist in "
        f"the CLI: {stale}. Remove them."
    )


def test_statuses_are_valid() -> None:
    bad = {
        cmd: entry.get("status")
        for cmd, entry in _parity().items()
        if entry.get("status") not in VALID_STATUSES
    }
    assert not bad, (
        f"Invalid status values (must be one of {sorted(VALID_STATUSES)}): {bad}"
    )


def test_cli_only_entries_have_a_reason() -> None:
    bad = sorted(
        cmd
        for cmd, entry in _parity().items()
        if entry.get("status") == "cli-only"
        and not str(entry.get("reason", "")).strip()
    )
    assert not bad, (
        f"cli-only entries must carry a non-empty one-line 'reason': {bad}"
    )


def test_real_panel_entries_have_tab_and_api() -> None:
    bad = sorted(
        cmd
        for cmd, entry in _parity().items()
        if entry.get("status") == "real-panel"
        and (
            not str(entry.get("tab", "")).strip()
            or not str(entry.get("api", "")).strip()
        )
    )
    assert not bad, f"real-panel entries must carry 'tab' and 'api': {bad}"


def test_real_panel_tabs_exist_in_the_sidebar() -> None:
    tabs = _dashboard_tab_ids()
    bad = {
        cmd: entry["tab"]
        for cmd, entry in _parity().items()
        if entry.get("status") == "real-panel" and entry.get("tab") not in tabs
    }
    assert not bad, (
        f"real-panel 'tab' must be a dashboard tab id from tabRegistry.ts "
        f"({sorted(tabs)}): {bad}"
    )


def test_real_panel_api_is_backed_by_client_and_server() -> None:
    """The evidence ratchet: a real-panel claim needs the endpoint on BOTH sides."""
    api_ts = _api_ts_text()
    serve = _serve_text()

    not_in_client = sorted(
        cmd
        for cmd, entry in _parity().items()
        if entry.get("status") == "real-panel" and entry["api"] not in api_ts
    )
    assert not_in_client == [], (
        "real-panel 'api' value not found in ui/dashboard/src/lib/api.ts for: "
        f"{not_in_client} — downgrade to builder-only or fix the endpoint."
    )

    not_in_server = sorted(
        cmd
        for cmd, entry in _parity().items()
        if entry.get("status") == "real-panel" and entry["api"] not in serve
    )
    assert not_in_server == [], (
        "real-panel 'api' value not found under src/novafabric/serve/ for: "
        f"{not_in_server} — downgrade to builder-only or fix the endpoint."
    )


#: The panels that show HITL records read them from the run record; the commands below
#: also re-check something (a context root, a signature, a delegation hop) that no panel does.
_HITL_WITH_PANEL = ("thread show", "override list", "rationale show")
_HITL_NEEDS_A_CHECK = ("context show", "context verify", "handoff list", "acted-as")


def test_hitl_panel_claims_stop_at_what_the_panel_does() -> None:
    parity = _parity()
    for name in _HITL_WITH_PANEL:
        assert parity[f"nova hitl {name}"] == {
            "status": "real-panel", "tab": "governance", "api": "/api/runs/",
        }, name
    for name in _HITL_NEEDS_A_CHECK:
        assert parity[f"nova hitl {name}"]["status"] == "builder-only", name


def test_only_score_submit_has_the_score_panel() -> None:
    parity = _parity()
    assert parity["nova score submit"] == {
        "status": "real-panel", "tab": "eval", "api": "/scores",
    }
    # `eval score add` takes a card ref and `list` reads stored scores: no route for either.
    for name in ("add", "list"):
        assert parity[f"nova eval score {name}"]["status"] == "builder-only", name


def test_inspect_shows_an_asset_not_a_run() -> None:
    assert _parity()["nova inspect"] == {
        "status": "real-panel", "tab": "registry", "api": "/api/assets/",
    }


def test_the_saved_views_bar_lists_saves_and_removes() -> None:
    parity = _parity()
    for name in ("list", "save", "rm"):
        assert parity[f"nova view {name}"] == {
            "status": "real-panel", "tab": "runs", "api": "/api/views",
        }, name
    # The bar shows what a view stores, but for the display settings, the creator and the file.
    show = dict(parity["nova view show"])
    assert "display settings" in show.pop("limited")
    assert show == {"status": "real-panel", "tab": "runs", "api": "/api/views"}
    # The bar applies a view to the run list; it does not run the view's query.
    assert parity["nova view run"]["status"] == "builder-only"


def test_the_rebuild_button_is_a_limited_panel() -> None:
    entry = dict(_parity()["nova rebuild-metadata-db"])
    assert "NOVA_OCS_BACKEND" in entry.pop("limited")
    assert entry == {
        "status": "real-panel", "tab": "storage", "api": "/api/admin/rebuild-metadata-db",
    }


def test_the_evidence_tab_shows_the_stored_media_provenance_of_a_run() -> None:
    parity = _parity()
    for name, says in {
        "show": "stored media provenance record",
        "output": "output receipts",
        "watermark show": "--bind",
    }.items():
        entry = dict(parity[f"nova provenance {name}"])
        limited = entry.pop("limited")
        assert says in limited, name
        assert "never refuses a run for its seal" in limited, name
        assert entry == {"status": "real-panel", "tab": "evidence", "api": "/api/runs/"}, name
    # Comparing again reads the media files and binding rewrites the capsule: no route does either.
    for name in ("verify", "bind"):
        assert parity[f"nova provenance {name}"] == {"status": "builder-only"}, name


def test_the_page_repeats_the_sentence_the_provenance_commands_print() -> None:
    panel = REPO_ROOT / "ui/dashboard/src/components/evidence/ProvenanceRecordPanel.tsx"
    assert HONESTY_LINE in panel.read_text(encoding="utf-8")


def test_the_evidence_tab_shows_the_stored_frontier_safety_records_of_a_run() -> None:
    parity = _parity()
    for name, says in {
        "control show": "--action filter",
        "tripwire list": "--framework filter",
        "signal list": "--type filter",
    }.items():
        entry = dict(parity[f"nova safety {name}"])
        limited = entry.pop("limited")
        assert says in limited, name
        assert "never refuses a run for its seal" in limited, name
        assert "refuses the whole block" in limited, name
        assert entry == {"status": "real-panel", "tab": "evidence", "api": "/api/runs/"}, name


def test_the_page_repeats_the_boundary_line_the_safety_commands_print() -> None:
    panel = REPO_ROOT / "ui/dashboard/src/components/evidence/FrontierSafetySection.tsx"
    assert IN_MISSION_BOUNDARY in panel.read_text(encoding="utf-8")


def test_no_command_claims_the_dashboard_token_panel() -> None:
    """The Admin tab issues and revokes `nova serve` tokens (``tokens.jsonl``).

    `nova server issue-token` and `revoke-token` act on `nova server` tokens, another store.
    """
    parity = _parity()
    claims = sorted(
        name
        for name, entry in parity.items()
        if str(entry.get("api", "")).startswith("/api/admin/tokens")
    )
    assert claims == []
    for name in ("issue-token", "revoke-token"):
        assert parity[f"nova server {name}"] == {"status": "builder-only"}, name


def test_the_api_key_panel_only_lists_keys() -> None:
    """The Admin tab has no control that creates, revokes or rotates an API key."""
    parity = _parity()
    for name in ("create", "revoke", "rotate"):
        assert parity[f"nova server api-key {name}"] == {"status": "builder-only"}, name
    assert parity["nova server api-key list"]["status"] == "real-panel"


#: The dashboard control, where there is one, does another job than the command.
_NOT_THE_COMMANDS_JOB = (
    "db upgrade",  # POST /api/db/upgrade always answers 501
    "server flush-jwks-cache",  # flushes the `nova serve` cache, not the running server's
    "promote propose",  # the Registry tab has no maker-checker proposal
    "promote approve",  # its Approve button is `nova approve`
)


def test_a_control_that_does_another_job_is_not_a_panel() -> None:
    parity = _parity()
    for name in _NOT_THE_COMMANDS_JOB:
        assert parity[f"nova {name}"] == {"status": "builder-only"}, name


def test_commands_a_tab_does_run_are_panels() -> None:
    parity = _parity()
    found = {
        name: (parity[f"nova {name}"].get("tab"), parity[f"nova {name}"].get("api"))
        for name in ("eval agent", "kg query", "kg audit", "ledger verify", "seal sign")
    }
    assert found == {
        "eval agent": ("registry", "/eval"),
        "kg query": ("kg", "/v1/kg/query"),
        "kg audit": ("kg", "/v1/kg/audit"),
        "ledger verify": ("spine", "/ledger"),
        "seal sign": ("seal", "/api/seal/sigstore/sign"),
    }
    assert parity["nova audit map"]["api"] == "/api/compliance/audit/report"
    # The Runs tab searches the stored text of runs.
    search = parity["nova search"]
    assert (search["status"], search["tab"], search["api"]) == (
        "real-panel", "runs", "/api/runs/search",
    )
    # The Incidents tab shows the record and every deadline of one incident, by id.
    assert parity["nova incident status"] == {
        "status": "real-panel", "tab": "incidents", "api": "/api/incidents",
    }
    explain = parity["nova policy explain"]
    assert (explain["status"], explain["tab"], explain["api"]) == (
        "real-panel", "policy", "/api/policy/explain",
    )


def test_a_panel_that_does_less_than_its_command_says_what() -> None:
    parity = _parity()
    for name, says in {
        "replay": "mocked",
        "seal sign": "--backend sigstore",
        "audit-log tail": "--source dashboard",
        "policy explain": "hash-chained",
        "ledger verify": "--pubkey",
        "erasure request": "refuses",
        "erasure status": "pii erasure-queue list",
        "kg status": "NOVA_KG_PATH",
        "kg alias list": "NOVA_KG_ALIAS_DB",
        "kg entity-queue list": "NOVA_KG_QUEUE_DB",
        "search": "--stream",
    }.items():
        assert says in parity[f"nova {name}"].get("limited", ""), name
