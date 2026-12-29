"""Guard: every `nova` CLI command carries an honest dashboard-parity class.

The dashboard ships a parity registry
(`ui/dashboard/src/components/dashboard/commands/commandParity.json`) classifying every
non-hidden CLI leaf command as one of:

- ``real-panel``  — a dashboard tab has a real panel backed by a server
  endpoint (the ``api`` value must appear in both ``ui/dashboard/src/lib/api.ts`` and
  ``src/novafabric/serve/``);
- ``console-run`` — no panel of its own, but its Commands-tab form can run it on a
  server started with ``--console-read`` (experimental) and shows the result
  below the form; the commands of the console read and upload tables;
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
from typing import get_args

from typer.testing import CliRunner

from novafabric.cli.consent import app as consent_app
from novafabric.cli.embodied import embodied_app
from novafabric.cli.hitl import NOTICE as HITL_NOTICE
from novafabric.cli.hitl import app as hitl_app
from novafabric.cli.insurance import IN_MISSION_BOUNDARY as LIABILITY_BOUNDARY
from novafabric.cli.insurance import app as insurance_app
from novafabric.cli.introspect import command_paths
from novafabric.cli.model import model_app
from novafabric.cli.science import app as science_app
from novafabric.cli.trust_path import trust_path_app
from novafabric.embodied import IN_MISSION_BOUNDARY as EMBODIED_BOUNDARY
from novafabric.federation.trust_path import IN_MISSION_BOUNDARY as TRUST_BOUNDARY
from novafabric.frontier_safety import IN_MISSION_BOUNDARY
from novafabric.hitl.consent import CONSENT_NOTICE
from novafabric.provenance.chain_report import BOUNDARY_LINE as MODEL_BOUNDARY
from novafabric.provenance.model_provenance import CheckpointStage
from novafabric.risk_transfer._guard import DETERMINATION_MARKERS
from novafabric.risk_transfer.liability import LiabilityRole
from novafabric.science.lab import LAB_BOUNDARY
from novafabric.trust.provenance._honesty import HONESTY_LINE

REPO_ROOT = Path(__file__).resolve().parents[2]
PARITY_JSON = (
    REPO_ROOT / "ui/dashboard/src/components/dashboard/commands/commandParity.json"
)
API_TS = REPO_ROOT / "ui/dashboard/src/lib/api.ts"
SERVE_DIR = REPO_ROOT / "src/novafabric/serve"
TAB_REGISTRY_TS = REPO_ROOT / "ui/dashboard/src/lib/tabRegistry.ts"

VALID_STATUSES = {"real-panel", "console-run", "builder-only", "cli-only"}
COMMANDS_DIR = PARITY_JSON.parent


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


def test_console_run_is_what_a_server_serves_without_a_panel() -> None:
    """The class follows the read and upload tables, so it cannot fall behind them."""
    served: set[str] = set()
    for name in ("consoleReadOperations.json", "consoleUploadOperations.json"):
        served |= set(json.loads((COMMANDS_DIR / name).read_text(encoding="utf-8")))
    parity = _parity()

    with_panel = {cmd for cmd in served if parity[cmd]["status"] == "real-panel"}
    classed = {cmd for cmd, entry in parity.items() if entry["status"] == "console-run"}

    assert sorted(classed) == sorted(served - with_panel), (
        "a command of the console read or upload table that has no panel is "
        '"console-run", and nothing else is'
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
_HITL_NEEDS_A_CHECK = ("context verify", "acted-as")
#: Shown on the Evidence tab as stored: each limit names a check of the command that the
#: page does not make.
_HITL_SHOWN_AS_STORED = {
    "context show": "whether the context root matches the items",
    "handoff list": "shown as stored, not as verified",
}


def test_hitl_panel_claims_stop_at_what_the_panel_does() -> None:
    parity = _parity()
    for name in _HITL_WITH_PANEL:
        assert parity[f"nova hitl {name}"] == {
            "status": "real-panel", "tab": "governance", "api": "/api/runs/",
        }, name
    for name in _HITL_NEEDS_A_CHECK:
        assert parity[f"nova hitl {name}"]["status"] != "real-panel", name
    for name, not_checked in _HITL_SHOWN_AS_STORED.items():
        entry = parity[f"nova hitl {name}"]
        assert (entry["status"], entry["tab"], entry["api"]) == (
            "real-panel", "evidence", "/api/runs/",
        ), name
        assert not_checked in entry["limited"], name


def test_only_score_submit_has_the_score_panel() -> None:
    parity = _parity()
    assert parity["nova score submit"] == {
        "status": "real-panel", "tab": "eval", "api": "/scores",
    }
    # `eval score add` takes a card ref: no route for it.
    assert parity["nova eval score add"]["status"] == "builder-only"


def test_the_eval_tab_reads_are_classed_with_their_limit() -> None:
    parity = _parity()
    for name in ("card show", "card verify", "score list", "score config get",
                 "score config list", "score config show"):
        entry = parity[f"nova eval {name}"]
        assert (entry["status"], entry["tab"]) == ("real-panel", "eval"), name
        # The routes exist only with the server option, so the capability page says so.
        assert "--console-read" in entry["limited"], name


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
    # Comparing again is asked of the server, through the read table.
    verify = dict(parity["nova provenance verify"])
    limited = verify.pop("limited")
    assert "when a person asks" in limited
    assert "--console-read" in limited
    assert "certificate chain is not checked" in limited
    assert verify == {"status": "real-panel", "tab": "evidence", "api": "/api/console/read/"}
    # Binding rewrites the capsule: no route does it.
    assert parity["nova provenance bind"] == {"status": "builder-only"}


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


def test_the_evidence_tab_shows_the_stored_embodied_records_of_a_run() -> None:
    parity = _parity()
    for name, says in {
        "odd show": "leaves the whole record out",
        "sim2real show": "embodied sim2real verify",
        "teleop list": "repeated direction",
        "timing show": "sensor clock domain",
    }.items():
        entry = dict(parity[f"nova embodied {name}"])
        limited = entry.pop("limited")
        assert says in limited, name
        assert "never refuses a run for its seal" in limited, name
        assert "no JSON output" in limited, name
        assert entry == {"status": "real-panel", "tab": "evidence", "api": "/api/runs/"}, name
    # Both checks walk or hash evidence: the server can run them, no screen does.
    for name in ("trajectory verify", "sim2real verify"):
        assert parity[f"nova embodied {name}"] == {"status": "console-run"}, name


_EMBODIED_SENTENCES = (
    "No ODD record in this capsule — nothing was recorded, which is not a finding about the "
    "system's operating domain.",
    "none recorded — not a finding that the system stayed inside its declared ODD",
    "verdict: null — NovaFabric records declared bounds and observed excursions; the safety "
    "judgement is the operator's assurance case.",
    "No sim2real binding recorded in this capsule — which says nothing about where the policy "
    "came from.",
    "the policy's simulation origin is recorded but not pinned — recorded, not fatal",
    "No teleop handoff recorded in this capsule — which is not a finding that no human took over.",
    "Handoffs are recorded, not performed or evaluated; operator refs are pseudonymous.",
    "No timing evidence recorded in this capsule — clock offsets and latencies are unrecorded.",
    "Timing is declared/observed evidence; NovaFabric synchronized, steered or corrected no clock.",
)


def test_the_page_repeats_what_the_embodied_commands_print(tmp_path: Path) -> None:
    digest = "sha256:" + "a" * 64
    recorded = {
        "odd": {"odd_ref": digest},
        "sim2real": {"sim_env_ref": digest, "deployment_run_id": "R1"},
        "teleop": [],
        "timing": [],
    }
    printed = ""
    for label, manifest in {
        "none": {"run_id": "R1"},
        "some": {"run_id": "R1", "facets": {"embodied": recorded}},
    }.items():
        capsule = tmp_path / label
        capsule.mkdir()
        # JSON is YAML, so this is a manifest the commands read.
        (capsule / "capsule.yaml").write_text(json.dumps(manifest), encoding="utf-8")
        for command in ("odd show", "sim2real show", "teleop list", "timing show"):
            args = [*command.split(), "--capsule", str(capsule)]
            result = CliRunner().invoke(embodied_app, args)
            assert result.exit_code == 0, (command, result.output)
            printed += " " + result.output
    # The terminal wraps long lines; the words and their order are what is compared.
    printed = " ".join(printed.split())
    panel = (REPO_ROOT / "ui/dashboard/src/components/evidence/EmbodiedSection.tsx").read_text(
        encoding="utf-8"
    )
    for sentence in (EMBODIED_BOUNDARY, *_EMBODIED_SENTENCES):
        assert sentence in printed, sentence
        assert sentence in panel, sentence


def test_the_evidence_tab_shows_the_stored_lab_records_of_a_run() -> None:
    parity = _parity()
    for name, says in {
        "lab show": "refuses the experiment and the instruments together",
        "instrument show": "refuses the whole block",
    }.items():
        entry = dict(parity[f"nova science {name}"])
        limited = entry.pop("limited")
        assert says in limited, name
        assert "looks only for common key shapes" in limited, name
        assert "never refuses a run for its seal" in limited, name
        assert "no JSON output" in limited, name
        assert entry == {"status": "real-panel", "tab": "evidence", "api": "/api/runs/"}, name
    # The server can run the verifiers, no screen does; `build` can write and no route does.
    for name in ("lab verify", "receipt verify"):
        assert parity[f"nova science {name}"] == {"status": "console-run"}, name
    assert parity["nova science receipt build"] == {"status": "builder-only"}


def test_the_page_repeats_what_the_science_commands_print(tmp_path: Path) -> None:
    # JSON is YAML, so this is a manifest the commands read.
    (tmp_path / "capsule.yaml").write_text(json.dumps({"run_id": "R1"}), encoding="utf-8")
    printed = ""
    for command in ("lab show", "instrument show"):
        args = [*command.split(), "--capsule", str(tmp_path)]
        result = CliRunner().invoke(science_app, args)
        assert result.exit_code == 0, (command, result.output)
        printed += " " + result.output
    # The terminal wraps long lines; the words and their order are what is compared.
    printed = " ".join(printed.split())
    panel = (REPO_ROOT / "ui/dashboard/src/components/evidence/ScienceSection.tsx").read_text(
        encoding="utf-8"
    )
    for sentence in (
        LAB_BOUNDARY,
        "No lab_experiment in this capsule.",
        "No instrument_provenance in this capsule.",
    ):
        assert sentence in printed, sentence
        assert sentence in panel, sentence


def test_the_evidence_tab_shows_the_stored_conversation_records_of_a_run() -> None:
    parity = _parity()
    for name, says in {
        "consent show": "no expiry is compared",
        "hitl context show": "context root matches",
        "hitl handoff list": "the signature check",
    }.items():
        entry = dict(parity[f"nova {name}"])
        limited = entry.pop("limited")
        assert says in limited, name
        assert "added field of a record is not shown" in limited, name
        assert "never refuses a run for its seal" in limited, name
        assert "does not check the seal" in limited, name
        assert "no JSON output" in limited, name
        assert entry == {"status": "real-panel", "tab": "evidence", "api": "/api/runs/"}, name
    # The receipts are checked on request, by the server, through the read table.
    verify = dict(parity["nova consent verify"])
    limited = verify.pop("limited")
    assert "when a person asks" in limited
    assert "--console-read" in limited
    assert "nothing about whether the consent was valid" in limited
    assert verify == {"status": "real-panel", "tab": "evidence", "api": "/api/console/read/"}
    # The commands that write, and the verifiers that need a file, have no screen.
    for name in (
        "consent record",
        "consent withdraw",
        "consent attest",
        "consent verify-attestation",
    ):
        assert parity[f"nova {name}"] == {"status": "builder-only"}, name
    assert parity["nova hitl context verify"] == {"status": "console-run"}


def test_the_page_repeats_what_the_conversation_commands_print(tmp_path: Path) -> None:
    receipt = {
        "consent_id": "c1",
        "subject_ref": "human:fp:9f2c4a1b7e0d5638",
        "purpose": "dpv:ServiceProvision",
        "action": ["dpv:Store"],
        "given_at": "2026-12-01T09:00:00Z",
        "withdrawable": True,
        "receipt_digest": "sha256:" + "a" * 64,
    }
    printed = ""
    for label, manifest in {
        "none": {"run_id": "R1"},
        "some": {"run_id": "R1", "facets": {"conversation": {"consent": [receipt]}}},
        "broken": {"run_id": "R1", "facets": {"conversation": {"turns": "x"}}},
    }.items():
        capsule = tmp_path / label
        capsule.mkdir()
        # JSON is YAML, so this is a manifest the commands read.
        (capsule / "capsule.yaml").write_text(json.dumps(manifest), encoding="utf-8")
        where = ["--capsule", str(capsule)]
        for app, args in (
            (consent_app, ["show", *where]),
            (hitl_app, ["context", "show", *where, "--turn", "t1"]),
            (hitl_app, ["handoff", "list", *where]),
        ):
            printed += " " + CliRunner().invoke(app, args).output
    # The terminal wraps long lines; the words and their order are what is compared.
    printed = " ".join(printed.split())
    panel = (REPO_ROOT / "ui/dashboard/src/components/evidence/ConversationSection.tsx").read_text(
        encoding="utf-8"
    )
    for sentence in (
        CONSENT_NOTICE,
        HITL_NOTICE,
        "Consent receipts: 0",
        "Handoffs: 0",
        "No decision-context receipt for turn",
        "not withdrawn",
        "facets.conversation is malformed",
    ):
        assert sentence in printed, sentence
        assert sentence in panel, sentence


def test_the_evidence_tab_shows_the_trust_and_liability_records_of_a_run() -> None:
    parity = _parity()
    for name, says in {
        "model chain show": "intact, unbound, broken or absent) is not shown",
        "trust-path show": "no signature is checked",
        "insurance liability show": "not a finding of fault or of coverage",
    }.items():
        entry = dict(parity[f"nova {name}"])
        limited = entry.pop("limited")
        assert says in limited, name
        assert "as the command refuses it" in limited, name
        assert "never refuses a run for its seal" in limited, name
        assert "does not check the seal" in limited, name
        assert "no JSON output" in limited, name
        assert entry == {"status": "real-panel", "tab": "evidence", "api": "/api/runs/"}, name
    # The verifiers walk a chain or check signatures: the server can run both, no screen does.
    assert parity["nova model chain verify"] == {"status": "console-run"}
    # Its form has no field for the anchors the server takes, so it offers no Run.
    assert parity["nova trust-path verify"] == {"status": "builder-only"}


def test_the_page_repeats_what_the_trust_and_liability_commands_print(tmp_path: Path) -> None:
    digest = "sha256:" + "a" * 64
    hop = {
        "from_org": "org:a",
        "to_org": "org:b",
        "statement_digest": digest,
        "anchor_digest": digest,
        "signature": "AAAA",
        "subject_public_key": "BBBB",
    }
    facets = {
        "model_provenance": {
            "model_id": "m",
            "checkpoint_chain": [
                {"stage": "base", "checkpoint_id": "b", "checkpoint_digest": digest}
            ],
        },
        "federation": {"trust_path": [hop]},
        "risk_transfer": {"liability_chain": [{"role": "principal", "party_ref": digest}]},
    }
    printed = ""
    for label, manifest in {"none": {"run_id": "R1"}, "some": {"facets": facets}}.items():
        capsule = tmp_path / label
        capsule.mkdir()
        # JSON is YAML, so this is a manifest the commands read.
        (capsule / "capsule.yaml").write_text(json.dumps(manifest), encoding="utf-8")
        where = ["--capsule", str(capsule)]
        for app, args in (
            (model_app, ["chain", "show", *where]),
            (trust_path_app, ["show", *where]),
            (insurance_app, ["liability", "show", *where]),
        ):
            printed += " " + CliRunner().invoke(app, args).output
    # The terminal wraps long lines; the words and their order are what is compared.
    printed = " ".join(printed.split())
    panel = (REPO_ROOT / "ui/dashboard/src/components/evidence/TrustSection.tsx").read_text(
        encoding="utf-8"
    )
    for sentence in (
        MODEL_BOUNDARY,
        TRUST_BOUNDARY,
        LIABILITY_BOUNDARY,
        "Liability-attribution chain (evidence, not a fault finding)",
        "UNVERIFIED; run `nova trust-path verify --anchor ORG=PUBKEY.pem` to walk it.",
        "no checkpoint chain recorded",
        "none (root)",
        "No trust path recorded (facets.federation.trust_path absent).",
        "No liability chain recorded (absent means not recorded — not that no party contributed).",
    ):
        assert sentence in printed, sentence
        assert sentence in panel, sentence


def test_the_page_holds_the_closed_lists_of_the_trust_and_liability_models() -> None:
    reader = (REPO_ROOT / "ui/dashboard/src/lib/trustRecords.ts").read_text(encoding="utf-8")

    def declared(name: str) -> list[str]:
        found = re.search(rf"const {name} = \[(.*?)\];", reader)
        assert found, name
        return re.findall(r"'([a-z_]+)'", found.group(1))

    assert declared("STAGES") == list(get_args(CheckpointStage))
    assert declared("ROLES") == list(get_args(LiabilityRole))
    markers = re.search(r"const DETERMINATION = /(.*?)/;", reader)
    assert markers
    assert markers.group(1).split("|") == list(DETERMINATION_MARKERS)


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
