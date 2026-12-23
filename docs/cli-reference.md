# CLI Reference

Both `nova` and `novafabric` refer to the same binary. NovaFabric is a
self-hosted, Apache-2.0 command-line toolkit that **captures, replays, diffs,
and audits** AI-agent and model runs. Every command works locally, without a
server, without accounts, and without network access to any NovaFabric-operated
service.

## nova dashboard

**Status: experimental** (ADR-0235). Widgets and dashboards are portable, versioned JSON files
under `$NOVAFABRIC_HOME/dashboards`. **Files are the storage, not an export format** — there is no
database table of user dashboards, so deleting that directory removes them with nothing left to
migrate. They live outside any capsule directory: capsules are signed evidence and stay read-only.

```bash
nova dashboard list                              # what is on disk
nova dashboard validate ./untrusted.widget.json  # check without installing
nova dashboard apply ./widgets/                  # install a file or a directory (idempotent)
nova dashboard show run-throughput               # print one as JSON
nova dashboard export run-throughput -o ./out.widget.json
```

The web dashboard's **Dashboards** view offers the same two steps for one document at a time
(experimental): *Validate* is a dry run through the same loaders, and *Save* stores exactly the
previewed bytes atomically, needs `operate` scope, and is audited. It refuses `builtin`
documents, symlinked targets and bodies over 256 KiB. Directory installs stay with `apply`.

A minimal widget:

```json
{
  "$novafabricWidget": true,
  "version": 1,
  "id": "run-throughput",
  "title": "Runs per day",
  "query": {"select": ["count()"], "group_by": ["status"], "since": "7d"},
  "presentation": {"chart": "bar"}
}
```

A dashboard **references** widgets by id and never inlines them, so one widget is reusable:

```json
{
  "$novafabricDashboard": true,
  "version": 1,
  "id": "ops",
  "title": "Ops",
  "widgets": [{"widget": "run-throughput", "position": {"x": 0, "y": 0, "w": 6, "h": 4}}]
}
```

⚠ **A widget is untrusted input.** These files are designed to be shared, so treat one that
arrives from outside as you would any other foreign input. `nova dashboard validate` checks the
JSON Schema first and then hands the embedded `query` to the same validator `nova query` uses, so
a widget cannot express a query the CLI itself forbids. The `id` field is the only one that
reaches a path and is constrained by the schema; there is no user-supplied code, no raw SQL, and
no templating.

`validate` picks and classifies files exactly as `apply` does: a directory contributes its
`*.widget.json` and `*.dashboard.json` files, and a `.dashboard.json` name is checked as a
dashboard. A directory with none of those exits 1 with "no dashboard files found", as `apply`
does: checking nothing is not a pass.

ⓘ **Fields this build does not recognise are preserved** on export, so a file authored by a newer
NovaFabric round-trips without losing its settings. A newer *format version* is refused rather
than parsed — a wrong chart is worse than no chart.


## What you will learn

This page is the complete reference for the `nova` CLI: every command, every
flag, every exit code, and the environment variables that configure them. It is
organized around the five NovaFabric primitives, so you can find the command by
knowing what you are trying to do:

- **Capture** a run into a portable, secret-scanned **Run Capsule** — see
  [Capture commands](#capture-commands-v02).
- **Replay** that capsule (or run a capsule check on it), or **diff** two runs as a
  CI gate — see [Replay commands](#replay-commands-v03).
- Trace **Lineage** (provenance, blast-radius, replay-chain, time-travel) and
  emit OpenLineage — see [Lineage commands](#lineage-commands-v04).
- Build a signed **Evidence Bundle** an auditor can verify offline (file digests and signatures
  with `sha256sum` and an ed25519 verifier; the full check with `nova verify`) — see
  [Trust layer commands](#trust-layer-commands-v04).
- Manage the **Asset Registry** and its eval-gated, maker-checker promotion
  lifecycle — see [Registry commands](#registry-commands-v01) and
  [Policy and governance](#policy-and-governance-v08).

### Getting the help you need at the terminal

Every command self-documents. When a detail here is ambiguous, the terminal is
the source of truth:

```bash
nova --help              # top-level commands, grouped into panels
nova capture --help      # any sub-command's flags, defaults, and examples
nova <group> <cmd> --help
nova --version           # installed version and its build: "novafabric X.Y.Z (build <sha>)" for a release build, "(git <sha>, not a release build)" from a source checkout, "(build unknown)" otherwise
nova --install-completion  # shell tab-completion for commands, flags, and enums
```

### How `nova --help` groups the commands

`nova --help` sorts the top-level commands into the panels below, top to
bottom, in this order (**works today**). The grouping only decides where a
command appears in that top-level list: every command keeps its name, flags,
defaults and its own `--help` text. The plain-text help (no Rich, e.g.
`TYPER_USE_RICH=0`) draws no panel boxes but lists the commands in the same
order. The [Command index](#command-index) below groups the same commands by
primitive and links to each section.

<!-- nova-help-panels:start (generated from src/novafabric/cli/help_panels.py; keep in sync) -->
| Panel | Commands, in `nova --help` order |
|---|---|
| Capture & replay | `capture` · `session` · `new-run-id` · `run` · `api-proxy` · `mcp-proxy` · `daemon` · `capture-ui` · `media` · `collector` · `replay` · `replay-equivalence` |
| Inspect & compare | `diff` · `diagnose` · `query` · `view` · `trend` · `search` · `insights` · `cost` · `pricing` · `energy` · `toolschema` |
| Lineage & provenance | `lineage` · `lineage-store` · `graph` · `memory` · `memstore` · `kg` · `provenance` · `model` · `dataset` · `export-rocrate` · `export-rocrate-science` · `export-c2pa` |
| Trust & evidence | `seal` · `verify` · `verify-envelope` · `merkle-tree` · `export-evidence` · `evidence` · `export` · `export-blob` · `import` · `scan-secrets` · `redact` · `redaction-xray` · `trust-radar` · `trust-path` · `ledger` · `mcp` |
| Evaluation & assurance | `eval` · `experiment` · `score` · `annotate` · `comment` · `assure` · `assure-case` · `assure-coverage` · `assure-baseline` · `assure-run` · `assure-impact` · `assure-alarm` · `assure-canary` · `drift` · `safety-case` |
| Registry & promotion | `register` · `suggest-register` · `list` · `inspect` · `asset` · `report` · `promote` · `approve` · `rollback` · `unregister` · `prompt` · `label` · `policy` |
| Compliance & governance | `classify` · `audit` · `incident` · `forensics` · `export-compliance` · `export-examiner` · `euaiact` · `aibom` · `export-annex-iv` · `export-nis2` · `export-ropa` · `export-aibom` · `export-hipaa-proof` · `export-nist-rmf` · `export-model-risk` · `export-model-independence` · `export-retention` · `export-adverse-action` · `export-cat` · `export-public-annex-viii` · `export-transparency-register` · `export-public-disclosure` · `export-foia` · `export-whistleblower` · `export-citizen-explanation` · `export-public-incident` · `export-election-disclosure` · `export-accessibility-claim` · `export-control-attestation` · `export-rai-scorecard` · `export-part11` · `export-system-card` |
| Sector & agent evidence | `a2a-card` · `a2a-objects` · `passport` · `hitl` · `safety` · `insurance` · `science` · `settlement` · `embodied` |
| Data governance & retention | `retention` · `hold` · `capsule` · `storage` · `preservation` · `migrate-format` · `erasure` · `pii` · `subject-proof` · `dsar` · `consent` |
| Server & operations | `serve` · `dashboard` · `server` · `login` · `logout` · `events` · `jobs` · `audit-log` · `backup` · `restore` · `db` · `rebuild-metadata-db` · `ingest-capsule` · `migrate` · `migrate-schema` · `migrate-to-postgres` |
| Setup & diagnostics | `init` · `doctor` · `validate` · `schema` · `support-bundle` |
<!-- nova-help-panels:end -->

### Maturity legend

NovaFabric ships regular 0.x releases (the CHANGELOG lists them). Most surfaces are
**experimental** in the sense that they work today and are covered by tests, but
their interfaces may change before the v1.0 on-disk schema freeze. This
reference labels each capability so you never mistake intent for implementation:

| Label | Meaning |
|---|---|
| **works today** | Implemented in `main`; tests pass; usable now |
| **experimental** | Implemented and tested, but the interface may change before v1.0 |
| **planned** / **future** | Documented design intent only — **not implemented**. Never invoke as if it exists. |

A handful of sections below describe **planned** cluster-scale surfaces (for
example, the NovaSeal signing service and the live topology dashboard). They are
included so the reference is complete about direction, and are marked
accordingly. Local capture, replay, diff, lineage, and Evidence Bundles never
require any of them.

## Command index

Commands grouped by primitive and task. Each entry links to its full section.

### Capture and proxies

| Command | Purpose |
|---|---|
| [`nova init`](#setup-v038) | Set up a local installation and signing keypair |
| [`nova capture`](#nova-capture-cmd) | Wrap any command; record it as a Run Capsule |
| [`nova session`](#nova-session-experimental-adr-0122) | Group N independent runs into one multi-turn session: new, add, list, reindex, show, export/verify-bundle/import (experimental); replay them in order, whole or a `--from/--to` slice (experimental, ADR-0123) |
| [`nova validate`](#nova-validate-path) | Validate a capsule or an asset spec |
| [`nova api-proxy`](#nova-api-proxy-v064) | Transparent LLM API proxy for non-Python clients |
| [`nova mcp-proxy`](#nova-mcp-proxy-experimental-v05x) | Transparent MCP stdio capture proxy |
| [`nova suggest-register`](#nova-suggest-register-capsule-ref-options) | Suggest assets to register from captured evidence |

### Replay, diff, and diagnose

| Command | Purpose |
|---|---|
| [`nova replay`](#nova-replay-capsule) | Re-run a capsule (mocked; intervention experimental) or check it (forensic / exact / semantic) |
| [`nova diff`](#nova-diff-capsule-a-capsule-b) | Structurally compare two capsules; CI regression gate |
| [`nova diagnose`](#nova-diagnose-run-id) | Attribute a failed run to its responsible step |
| [`nova query`](#nova-query-experimental-adr-0129) | Aggregate metrics across local capsules, offline (experimental) |
| [`nova search`](#nova-search-experimental-adr-0204) | Full-text search over redacted capsule content (experimental) |
| [`nova view`](#nova-view-experimental-adr-0130) | Saved views: save, list, show, run, delete named query definitions (experimental) |
| [`nova trend`](#nova-trend-experimental-adr-0131) | Score/cost/latency trend report over local capsules: JSON + optional static HTML (experimental) |
| [`nova cost estimate`](#nova-cost-estimate-experimental-adr-0133) | Offline per-capsule cost: recorded vs catalog-estimated (experimental) |
| [`nova cost attribute`](#nova-cost-attribute-experimental-adr-0146) | Attribute recorded spend to productive vs wasted outcomes — descriptive (experimental) |
| [`nova cost fairness`](#nova-cost-fairness-experimental-adr-0146) | Per-agent cost/energy/calls fairness ledger: share, Gini, max/mean — descriptive (experimental) |
| [`nova cost rollup`](#nova-cost-rollup-experimental-adr-0146) | Roll per-agent cost up the acted-as delegation chain: self/subtree cost + exact conservation — report-only (experimental) |
| [`nova cost usage-breakdown`](#nova-cost-usage-breakdown-experimental-adr-0132) | Token usage-type composition of a capsule — descriptive (experimental) |
| [`nova pricing`](#nova-pricing-listshowadd-experimental-adr-0133) | Local model-pricing catalog: list, show, add (experimental) |
| [`nova drift`](#offline-drift-and-tool-schema-analysis-experimental-adr-01470148) | Collects samples from sealed capsules, then runs the offline drift, silent-failure, root-cause and behavioral-fingerprint detectors over them (experimental) |
| [`nova capture-ui`](#nova-capture-ui-experimental-adr-0148-d3) | Computer-use GUI actions and observations; typed text is a salted digest, never raw (experimental) |
| [`nova provenance`](#nova-provenance-experimental-adr-0148-d1) | Bind C2PA manifests to captured media hashes; read watermark-presence claims (experimental) |
| [`nova toolschema impact`](#nova-toolschema-impact-experimental-adr-0148) | Which historical runs break under a new tool schema (experimental) |

### Lineage

| Command | Purpose |
|---|---|
| [`nova lineage provenance`](#nova-lineage-provenance) | What a node depends on (forward) |
| [`nova lineage blast-radius`](#nova-lineage-blast-radius) | What depends on a node (backward) |
| [`nova lineage replay-chain`](#nova-lineage-replay-chain) | Trace a run back to its original capture |
| [`nova lineage time-travel`](#nova-lineage-time-travel) | Lineage state as of a timestamp |
| [`nova lineage emit-openlineage`](#nova-lineage-emit-openlineage) | Emit OpenLineage 2.0.2 events |
| [`nova lineage metrics`](#nova-lineage-metrics) | Hubs + single points of failure (experimental, ADR-0212) |
| [`nova lineage root-cause`](#nova-lineage-root-cause) | Rank upstream root-cause suspects (experimental, ADR-0213) |
| [`nova lineage export-graph`](#nova-lineage-export-graph) | GraphML/GEXF/Cypher export (experimental, ADR-0214) |
| [`nova lineage consume`](#nova-lineage-consume-experimental-cluster-scale) | Run the NATS JetStream LineageConsumer daemon (experimental, cluster-scale, ADR-0061/0066/0219) |
| [`nova insights`](#nova-insights) | Synthesized graph-intelligence report (experimental, ADR-0215) |
| [`nova graph agent`](#nova-graph-agent-experimental-adr-0124) | Reconstruct one run's execution DAG from its capsule (experimental) |

### Trust layer and evidence

| Command | Purpose |
|---|---|
| [`nova scan-secrets`](#nova-scan-secrets-capsule) | Report secrets/PII in a capsule's redaction proof |
| [`nova redact`](#nova-redact-capsule) | Re-scan and update a capsule's redaction proof |
| [`nova export-evidence`](#nova-export-evidence-capsule---output-bundlezip) | Build a signed Evidence Bundle ZIP |
| [`nova export --html`](#nova-export---html-capsule-dir) | Shareable single-file offline HTML capsule viewer (experimental) |
| [`nova verify-envelope`](#nova-verify-envelope-envelopejson---key-pem) | Verify a DSSE envelope's Ed25519 signature |
| [`nova assure`](#nova-assure-capsule-path-v025-e-10) | OWASP LLM Top 10 evidence checks |
| [`nova verify`](#nova-verify-capsule) | Verify a capsule's NovaSeal seal (experimental) |
| [`nova export-blob`](#nova-export-blob---dest-uri) | Batch capsule export with a signed completeness manifest (experimental) |
| [`nova import`](#nova-import-source) | Verified batch import of a blob export — DR restore, air-gap transfer, migration (experimental) |
| [`nova comment`](#nova-comment-add--list-experimental-adr-0121) | Append-only human annotations on capsule evidence |
| [`nova annotate`](#nova-annotate-experimental-adr-0118) | Human annotation queues — route subjects to reviewers, emit HUMAN scores |
| [`nova score submit`](#nova-score-submit-experimental-adr-0119) | Submit an externally-computed score for a capsule (append-only) |
| [`nova merkle-tree`](#nova-merkle-tree-document-experimental-adr-0172) | Render an Evidence Provenance Merkle proof tree from a sealed capsule's hashes (experimental) |
| [`nova trust-radar`](#nova-trust-radar-verification----capsule-dir-experimental-adr-0173) | Trust Attestation Radar over a capsule's verification output (experimental) |
| [`nova trust-path`](#nova-trust-path-show--verify-experimental-adr-0168) | Show / offline-verify a transitive cross-org trust path against anchors you pin (experimental, NF-363) |
| [`nova redaction-xray`](#nova-redaction-xray-document----capsule-dir-experimental-adr-0174) | Redaction / secret-scan X-Ray of a capsule's protection metadata (experimental) |
| [`nova assure-case`](#nova-assure-case-document-experimental-adr-0166) | Inspect an assurance-case document: validity, currency, conformance, defeaters (experimental) |
| [`nova assure-coverage`](#nova-assure-coverage-document-experimental-adr-0166) | Structural coverage of an assurance case — counts and gaps, never a grade (experimental) |
| [`nova passport`](#nova-passport-issue--verify-experimental-adr-0149) | Portable agent passport: issue + offline verify (experimental) |
| [`nova embodied`](#nova-embodied-odd-show--trajectory-verify-experimental-adr-0162) | Embodied-agent evidence: ODD record (verdict always null) + perception→actuation trajectory chain verify, offline (experimental); sim2real show/verify, teleop list, timing show ([P3](#nova-embodied-sim2real-show--verify--teleop-list--timing-show-experimental-adr-0162-p3)) |
| [`nova hitl`](#nova-hitl-thread--context--override--rationale-experimental-adr-0150) | Human-agent accountability: conversation thread, decision-context receipt re-check, overrides, surfaced rationale; [handoffs and acted-on-behalf bindings](#nova-hitl-handoff-list--acted-as-experimental-adr-0150-p3) — read-only (experimental) |
| [`nova consent`](#nova-consent-record--withdraw--show--verify--attest--verify-attestation-experimental-adr-0150-p3) | ISO/IEC TS 27560-shaped consent receipts: record into a capsule, record a withdrawal, show, offline re-check — never asserts legal validity (experimental) |
| [`nova memstore`](#nova-memstore-access-ledger--derive--provenance-experimental-adr-0171) | Shared-store governance evidence: access ledger (`contained:false` = evidence, not enforcement), cross-run read → seeding-write back-trace, source → write → runs fan-out — offline over explicit capsules (experimental) |

### Registry, promotion, and evaluation

| Command | Purpose |
|---|---|
| [`nova register`](#nova-register-specyaml) / [`nova list`](#nova-list---type-type---status-status---stale---stale-days-n) / [`nova inspect`](#nova-inspect-nameversion) | Register and browse assets |
| [`nova promote`](#nova-promote) | Direct or maker-checker promotion through the lifecycle |
| [`nova rollback`](#nova-rollback-name---actor-id) / [`nova unregister`](#nova-unregister-nameversion) | Roll back or remove asset versions |
| [`nova prompt`](#prompt-versioning-commands-experimental-adr-0112) | Immutable, content-addressed prompt versions: register, get, list, history, diff + composition: compose, tree (experimental) |
| [`nova label`](#deployment-label-commands-experimental-adr-0113) | Deployment labels: movable named pointers to immutable asset versions; protected labels move via maker-checker (experimental) |
| [`nova eval`](#nova-eval-agent) | Run and compare evaluation suites |
| [`nova experiment`](#nova-experiment-run--list--show--compare-experimental-adr-0120) | Dataset-experiment harness: per-item runs + A/B regression gate (experimental) |
| [`nova approve`](#nova-approve-nameversion) | Approve a `pending_approval` asset |

### Compliance and governance exports

| Command | Regulation |
|---|---|
| [`nova export-annex-iv`](#nova-export-annex-iv-capsule---output-dir-dir---deployment-id-id) | EU AI Act Annex IV |
| [`nova export-nis2`](#nova-export-nis2-capsule---output-file---incident-id-id) | NIS2 Directive Art. 23 |
| [`nova export-ropa`](#nova-export-ropa-capsule---output-file) | GDPR Art. 30 RoPA |
| [`nova export-nist-rmf`](#nova-export-nist-rmf-capsule---output-file) | NIST AI RMF 1.0 |
| [`nova classify run`](#nova-classify-run) | EU AI Act / NIST RMF / OMB risk tier |
| [`nova audit map`](#nova-audit-map) / [`nova audit report`](#nova-audit-report) | Multi-profile control coverage |
| [`nova retention`](#retention-scheduler-adr-0134) | WORM-aware, audited retention sweep (plan/apply/status/explain) |
| [`nova forensics timeline`](#nova-forensics-timeline-experimental-adr-0155) | Incident forensic timeline over event records, with opt-in seal checks of the cited capsules (experimental) |
| [`nova dsar`](#nova-dsar-assemble-experimental-adr-0161) | Subject-rights (DSAR) package assembly + SLA clock (experimental) |
| [Sector & transparency exports](#sector-and-transparency-export-commands-experimental) | 13 `nova export-*` renderers (experimental): SR 11-7 model risk, 21 CFR Part 11, RAI scorecard, EU AI Act Annex VIII, algorithm registers, public-sector disclosure, FOIA, whistleblower, citizen explanation, public incident, election disclosure, accessibility claim, control attestation |

> The compliance surfaces above produce **evidence that supports** compliance
> workflows. They do not certify or guarantee compliance with any regulation.
> See the disclaimers on each command.

#### Provenance marking — `evidence_source` (ADR-0197, experimental)

Field-group–structured exporters (`export-annex-iv`, `export-nis2`, and the
incident-store AIM/DORA projections) tag every field-group with an
**`evidence_source`** marker so a regulated consumer can tell how NovaFabric
established each value — never blurring an operator assertion into a
capsule-verified fact:

| Value | Meaning |
|---|---|
| `operator_asserted` | The value came from operator-authored input; NovaFabric did not check it. |
| `capsule_verified` | NovaFabric resolved this from a capsule and re-performed the binding. Carries an `evidence_ref` (`capsule_id` + `content_digest` [+ optional `seal_envelope_path`]) a third party can re-check offline. |
| `unverifiable` | NovaFabric attempted verification and could not complete it (missing capsule, unresolvable digest, absent seal) — reported, never downgraded to an assertion. |

The marker is **additive and optional** on the wire (a pre-ADR-0197 document
deserializes with `evidence_source: null`). As of **v0.66.0 it is applied across
the whole compliance-export layer** — the field-group exporters (v0.65.0) plus
all thirteen pure-projection families (Part 11, SR 11-7 model risk, DSAR, FOIA,
whistleblower, transparency register, Annex VIII, public-sector disclosure, RAI
scorecard, control attestation, citizen explanation, accessibility claim,
election/public-incident disclosure). Each pure projection is `operator_asserted`
with checked gaps marked `unverifiable`; a supplied capsule ref is never reported
as `capsule_verified` until a collector actually re-performs the sealed binding.
Status: **experimental**.

### Lifecycle events (experimental)

| Command | Purpose |
|---|---|
| [`nova events tail`](#nova-events-tail) | Read the local append-only lifecycle-event log |
| [`nova events emit`](#nova-events-emit) | Manually emit a lifecycle event (test a wired CI hook) |

### Server mode and storage

| Command | Purpose |
|---|---|
| [`nova dashboard`](#nova-dashboard) | Manage dashboards and widgets as portable JSON files (ADR-0235) |
| [`nova serve --experimental`](#nova-serve---experimental) | Local dashboard (loopback, single-user; not read-only — Layer B mutations ship) |
| [`nova server start`](#nova-server-start) | Multi-user REST API (Postgres/SQLite, OIDC, RBAC) |
| [`nova server saml-metadata`](#nova-server-saml-metadata) | Emit the SAML SP metadata XML for IdP registration (experimental) |
| [`nova server scim-map-group`](#nova-server-scim-map-group-group-role-experimental-adr-0139-d3) | Declare IdP-group → RBAC-role mappings for SCIM provisioning (experimental) |
| [`nova server list-scim-events`](#nova-server-list-scim-events-experimental-adr-0139-d5) | Read-only SCIM provisioning audit trail (experimental) |
| [`nova server api-key`](#nova-server-api-key-create-experimental-adr-0193) | First-class API keys: create, list, revoke, rotate (experimental) |
| [`nova server usage`](#nova-server-usage-reconcile-experimental-adr-0208) | Usage-ledger drift reconciliation and chargeback CSV/NDJSON export (experimental) |
| [`nova login`](#nova-login) / [`nova logout`](#nova-logout) | Log in through a server's demo device grant (testing only) / remove stored credentials |
| [`nova doctor`](#nova-doctor---check-extras---check-storage---check-scheduler---check-tokens---check-server---check-cves) | Installation, storage, scheduler/env-var, token-at-rest diagnostics, a read-only server deployment preflight, and known advisories from an offline snapshot |
| [`nova migrate-to-postgres`](#nova-migrate-to-postgres) | Migrate the local SQLite registry to Postgres |
| [`nova migrate-format`](#nova-migrate-format-experimental-adr-0165-nf-332) | Record a format-migration hop in a preservation facet; verify the chain offline (experimental) |
| [`nova preservation`](#nova-preservation-experimental-adr-0165-nf-333334) | Record/verify crypto re-seal events and LTV timestamp-renewal chains in a preservation facet (experimental, record-only) |
| [`nova settlement`](#nova-settlement-experimental-adr-0163-nf-315) | Walk the A2A payment-provenance chain in a settlement facet offline (experimental, record-only; moves no money) |
| [`nova backup`](#nova-backup-create-experimental-adr-0181--adr-0216) / [`nova restore`](#nova-restore-set-path-experimental-adr-0181--adr-0211) | Evidence-grade backup sets: create, verify offline, restore (local + automated pg restore, experimental) |
| [`nova support-bundle`](#nova-support-bundle-experimental-adr-0187) | Redacted diagnostics tarball for support, written locally (experimental) |
| [`nova audit-log`](#nova-audit-log-export-experimental-adr-0191) | Export local audit logs for SIEM ingestion (OCSF / CEF / native JSONL, experimental) |

For everything else — the knowledge graph, energy receipts, the accountability
ledger, HPC collector binaries, and the full environment-variable table — use
your browser's find, or jump to
[Environment variables](#environment-variables).

---

## Setup (v0.38)

### nova init

Initialise a local NovaFabric installation (pip install path only — docker-compose is
self-initialising via its entrypoint).

Creates the directory structure under `NOVAFABRIC_HOME` and generates an Ed25519 signing
keypair (used to sign Evidence Bundle exports, `nova export-evidence --key`). Safe to run
multiple times — existing keys are never overwritten unless `--force` is passed.

`nova init` does **not** turn on capsule sealing. It prints `nova seal init` as an optional
next step and reports whether sealing is configured; sealing stays opt-in (ADR-0301).

```bash
nova init                        # uses $NOVAFABRIC_HOME (default ~/.novafabric)
nova init --home /data/nova      # custom home
nova init --force                # regenerate signing keypair (old pair archived)
nova seal init                   # optional next step: local, self-asserted sealing
```

**Options**

| Flag | Description |
|---|---|
| `--home PATH` | Override `NOVAFABRIC_HOME` for this run. A home inside a sealed capsule is refused (exit 2) |
| `--force` | Regenerate the Ed25519 keypair even if one already exists. The old pair is **moved** to `keys/archive/<UTC>/` (mode 700), never deleted, and a warning says Evidence Bundles signed with it verify only with the archived public key. Refused (exit 1) when `novaseal.yaml` signs capsules with that same key — rotate with `nova seal init --force` instead |

**Created paths**

| Path | Purpose |
|---|---|
| `$NOVAFABRIC_HOME/capsules/` | Default capsule storage |
| `$NOVAFABRIC_HOME/keys/signing_key.pem` | Ed25519 private key (mode 600) |
| `$NOVAFABRIC_HOME/keys/signing_key.pub.pem` | Ed25519 public key |
| `$NOVAFABRIC_HOME/replays/` | Replay result storage |

> **Note:** docker-compose users do not need `nova init`.  The container entrypoint
> handles first-boot setup automatically.

---

## Capture commands (v0.2)

### nova capture \<cmd...\>

Wrap a command and record its execution as a replayable run capsule.

```bash
nova capture python train.py --lr 0.001
nova capture -- python -c "import sys; sys.exit(1)"
nova capture --output-dir /mnt/runs python agent.py
```

Options:
- `--output-dir, -o PATH` — base directory for capsule storage (default: `$NOVAFABRIC_HOME/capsules/`)
- `--daemon` / `--no-daemon` — hand a plain capture to the [warm capture daemon](warm-capture-daemon.md) when one is running; falls back to in-process capture when none is (experimental).
- `--timeout FLOAT` — wall-clock deadline in seconds for the captured command: a positive, finite number (`inf`, `nan`, zero and negative values are a usage error, exit 2). Unset, `local`, `docker` and `kubernetes` use 600 s. For `slurm`, `lsf` and `pbs` the value becomes the job's time limit (`--time` in minutes, rounded up, `-W`, `-l walltime=`; an explicit `time`/`walltime` runner option wins); unset, Slurm uses the partition default, LSF `1:00` and PBS `01:00:00`, and NovaFabric stops polling the job after 3600 s. Increase for long-running agents: `nova capture --timeout 3600 python agent.py`
- **Output cap.** For `slurm`, `lsf` and `pbs`, as for `local`, the capsule keeps the first 64 MiB of the job's stdout and of its stderr, with a line saying how many bytes were not kept. The log files themselves are left as the scheduler wrote them.
- **Working directory.** A `slurm` job runs in the directory you ran `nova capture` in (`sbatch --chdir`), like `local`, `lsf` and `pbs` jobs, so that directory must be on the shared filesystem for relative paths in the command to resolve. Releases up to v0.110.0 ran it in the capsule store directory, where `python agent.py` could not find `agent.py`.
- **When `--timeout` passes**, the runner stops the job before the capsule is sealed, so it cannot keep writing into it: `local` kills the process group, `docker` removes the container (`docker rm -f`), and `slurm`/`lsf`/`pbs` cancel the job (`scancel`/`bkill`/`qdel`). `runner_metadata` records `cancelled` (and `cancel_error` when the cancel failed). Before, batch jobs and containers ran on after the timeout. For `local` the deadline applies to the workload's own exit: a detached child (`setsid`, a daemon it started) that keeps stdout or stderr open neither stretches the run nor turns a success into a timeout — the capsule records the workload's exit code and notes that later output was not captured (releases up to v0.107.0 waited for the pipes to close, recorded `exit_code: 124`, and could block for the detached child's whole life).
- **A seal that fails** (a signing profile is configured, but the TSA is unreachable, the Merkle log is locked, or the manifest gate refuses): the capsule is left unsealed with the reason in `metadata.finalization_error` — as adapter and `@agent` capsules already did — and `nova capture` prints `✗ Capsule not sealed: <reason>` after `Capsule written`; the exit code stays the workload's. Releases up to v0.107.0 printed only `✓ Capsule written` and recorded nothing.
- **Interrupting a capture** (`local` runner): Ctrl-C, or SIGTERM/SIGHUP/SIGQUIT sent to `nova capture` (a scheduler, `kill`, a closing terminal, Ctrl-\), is forwarded to the workload's process group; the workload gets 10 s to exit, then SIGKILL, and `nova capture` exits `130` (Ctrl-C) or `128+signal`. A second Ctrl-C during those 10 s SIGKILLs the workload's group at once and exits `130` without finalising the capsule. Once the workload has stopped, the capsule is finalised as usual — secret scan, redaction proof, `capsule.yaml`, seal if configured — with `status: aborted`, the workload's `exit_code` (130 or 128+signal) and `error.type: WorkloadInterrupted`. A second Ctrl-C during that finalisation abandons it. A signal `nova capture` was started with ignored is not forwarded and stays ignored in the workload: under `nohup nova capture …` a closing terminal's SIGHUP ends neither (releases before this fix forwarded it and stopped the workload). Releases up to v0.107.0 left the workload running unsupervised and the capsule unfinalised, with the streams it had written unscanned.
- **While the capsule is being written** (after the workload ended): a first SIGTERM, SIGHUP or SIGQUIT waits until the capsule is finished, then `nova capture` exits with the workload's status; a second one ends it at once. If writing fails (a full disk, Ctrl-C), the recorded streams are redacted before it exits. With `--masker`, `--masking-config`, `.novafabric/masking.yaml` or `--pii-subject`, the maskers may not have run, so every file they read is withheld (replaced with a marker, or deleted when the marker cannot be written) and the message says so. The same holds for `nova experiment run`, which reads the project's `masking.yaml`. When redacting or withholding is impossible too, the capsule stays owner-only without `capsule.yaml` and the `nova doctor --recover` command is printed. On a full disk `nova capture` exits with a failed workload's status, and `1` after a successful one. Runs delegated to the warm capture daemon behave the same way.
- **Interrupting a remote capture** (`slurm`, `lsf`, `pbs`, `docker`, `kubernetes`): the same
  Ctrl-C or forwarded signal cancels the job — `scancel`/`bkill`/`qdel`, `docker rm -f`, or
  `kubectl delete job`. A batch scheduler is then polled (at most every 1 s, up to 6 times) until
  it reports the job stopped; `docker rm -f` returns once the container is gone; a Kubernetes pod
  writes only inside the pod (nothing is copied back), so an accepted delete suffices. Only then
  is the capsule finalised as `status: aborted`, as above, with `runner_metadata.cancelled: true`;
  `nova capture` exits `130` or `128+signal`. A job whose cancel failed, or that still reports
  running, is **left unfinalised** and a warning names it, because it may still write into the
  capsule. A second Ctrl-C during the cancel stops at once.
  An interrupt during submission itself (before the scheduler returned a job id) cannot cancel
  anything. Releases up to v0.107.0 abandoned the job on any interrupt — it ran on, on the
  allocation, with no capsule finalised.
- `--runner {local,docker,kubernetes,slurm,lsf,pbs}` — execution backend (default: `local`). Tab-completion available via `nova --install-completion`.
  - Every runner except `local` forwards **only** `NOVAFABRIC_*` environment
    variables into the workload, plus `PATH` for `slurm` and whatever you name in
    `extra_env` for `docker`/`kubernetes`/`slurm`/`lsf` (ADR-0270, ADR-0311), e.g.
    `--runner-option extra_env=LOG_LEVEL=debug`. `local` runs as you, on your
    machine, and keeps your full environment.
  - `extra_env` (and `kubernetes`'s `node_selector`) takes either
    `K=V,K2=V2` or a JSON object of strings,
    `--runner-option extra_env='{"LOG_LEVEL":"debug","HF_HOME":"/a,b"}'`; use the
    JSON form when a value contains a comma. A malformed JSON object (invalid JSON, a
    non-string value, an empty or repeated name) fails the run at setup with
    `failed_setup`, before anything is submitted. (Earlier releases silently ignored
    the JSON form, so the job ran without those variables.) A comma inside a `K=V`
    value (`extra_env=NO_PROXY=localhost,127.0.0.1`) fails setup the same way, naming
    the key, instead of cutting the value at the comma. Docker's `extra_volumes` is
    comma-separated too; a mount option such as `z` in `/data:/data:ro,z` stays on
    its spec.
  - **The capsule is untrusted once the workload has run.** With `docker` the
    capsule directory is mounted read-write into the container. Before any
    host-side read or write, capture removes (never follows) a link, FIFO or
    other special file the workload planted at a capsule-managed path, and marks
    the capsule tampered (`metadata.capture_tampered`, `capture-health.json`
    `tampered_entries`, a `stream_tampered` proof target). Capture still exits
    with the workload's exit code and prints `✗ capture integrity: ...`;
    `nova verify` and `nova validate` fail such a capsule. See
    [Run Capsule anatomy](./architecture/run-capsule.md#after-the-workload-runs-the-capsule-is-untrusted-input).
  - **A capture that stops part way never leaves a capsule that passes as finished**
    (**works today**). If the `nova capture` process is killed (even with SIGKILL, when
    no handler runs) or a write fails with the disk full, the capsule has no
    `capsule.yaml` or one that still carries `metadata.capture_incomplete`, and
    `nova validate` and `nova verify` fail it (exit 1). An append to a JSONL stream
    that fails part way leaves no partial record; a stream that still ends in one
    fails `nova validate` (`<stream>: the last line is a partial record ...`); a whole
    line of a capsule `*.jsonl` stream that is not valid JSON (for example an
    interrupted record a later append moved onto its own line) fails
    `nova validate` in `scores.jsonl`, `comments.jsonl`, `attestations.jsonl` and
    `lineage.jsonl` (the strict streams) and is an advisory warning
    in any other stream. A full disk (`ENOSPC`,
    `EDQUOT`) while the capsule is written is reported in one line,
    `✗ nova capture stopped: No space left on device (errno 28) ...`, exit 1. See
    [If a capture stops part way](./architecture/run-capsule.md#if-a-capture-stops-part-way).
  - **Where an `extra_env` value is visible.** A value typed on the command line is in
    `nova capture`'s own argv, which every user on the host can read with `ps` for as
    long as the run lasts — including the whole time a batch job is queued and running.
    `slurm` and `lsf` hand the job script (with the `export` lines) to `sbatch` / `bsub`
    on **stdin**, never on their command line and never as a file in the capsule
    directory; the scheduler then stores it with the job, readable by you and the
    scheduler's administrators. `docker` passes each variable as `docker run -e K`
    with the value in the `docker` client's own environment, never on its command
    line (the value is still in `docker inspect`; names the docker client itself
    reads — `PATH`, `HOME`, `DOCKER_*`, proxies — stay `-e K=V`, see
    [`operator-guide.md`](operator-guide.md) §3.2); `kubernetes` writes it into the
    Job object as a literal `value:`. Treat
    `extra_env` as visible to the cluster's operators, and prefer a credential the job
    reads from a file only you can read.
  - **`kubernetes`: `secret_env` (experimental, new in v0.111.0).**
    `--runner-option secret_env=OPENAI_API_KEY=llm-creds:api-key` (or a JSON object,
    `'{"OPENAI_API_KEY":"llm-creds:api-key"}'`) fills the variable from key `api-key`
    of the `Secret` `llm-creds` in the Job's namespace: the Job carries
    `valueFrom.secretKeyRef`, never the value, and the runner never reads the Secret.
    A malformed item (not `NAME=SECRET:KEY`, a Secret name that is not a DNS-1123
    subdomain, a repeated name), a name also given in `extra_env`, or
    `NOVAFABRIC_CAPSULE_DIR` fails the run at setup (`failed_setup`, exit `127`)
    before anything is submitted; the error names the variable, never the value. A
    missing Secret or key is seen while the Job runs: a container left Waiting with
    `CreateContainerConfigError` (or `InvalidImageName`) for 30 seconds without a gap
    deletes the Job and fails the run at setup (exit `127`), naming the reason and
    Kubernetes' message. `ImagePullBackOff`/`ErrImagePull` never end the run early;
    the timeout error names one if it was the last reason seen. See
    [`operator-guide.md`](operator-guide.md) §3.4.
  - `slurm` and `lsf` also run `sbatch` / `bsub` with a minimal environment (the
    scheduler client's own `SLURM_*`/`SBATCH_*` or `LSF_*`/`LSB_*` variables, login
    basics such as `PATH`/`HOME`/`USER`/the POSIX `LC_*` names, `NOVAFABRIC_*` and
    `extra_env`), because
    both schedulers copy the submitting process's environment into the job by
    default. **Behaviour change (v0.106.0):** a SLURM or LSF job no longer inherits
    API keys from your shell — pass them with `extra_env` (see the visibility note
    above). `extra_env` names must be shell identifiers; values are single-quoted in
    the job script, so `$`, backticks, `;` and `&` reach the job verbatim and are never
    expanded or executed by its shell. The same quoting applies to the command's own
    arguments in the `slurm`, `lsf` and `pbs` job scripts: `$VAR` in an argument is
    passed literally, as the `local` runner does.
  - **Experimental, since v0.105.0** ([ADR-0307](./decisions.md)): the capsule records
    which runner ran the workload as `host.runner.name`. `docker` and `kubernetes`
    also record `host.runner.image`: the `image=` reference plus the digest the
    runtime resolved (`docker image inspect` before and after the run; the pod's
    `status.imageID`), or `unresolved_reason` when none could be resolved. The
    digest is never taken from the tag. Inside a Slurm job (any runner), or with
    `--runner slurm`, `host.slurm` records the job id, array ids, partition,
    cluster, node count and a hash of the node list, from an explicit `SLURM_*`
    allow-list. Field list:
    [run-capsule.md](architecture/run-capsule.md#hostrunner-and-hostslurm-experimental-adr-0307).
- `--runner-option KEY=VALUE` — runner-specific option, repeatable (e.g. `image=myorg/agent:latest` for `docker`, `extra_env=…` for the remote runners, `time=`/`walltime=` for the schedulers). Must contain `=` and a non-empty key, else exit 2. Keys each runner reads are listed in [operator-guide.md](operator-guide.md).
- `--environment TEXT` — **experimental** ([ADR-0126](./decisions.md)). Deployment-environment tag recorded verbatim on the capsule as the additive optional `deployment_environment` field (with its provenance in `environment_source`): conventionally `production` | `staging` | `development` | `test`, or any custom string (e.g. `prod-eu`, `canary` — a value outside the conventional four warns but is accepted). Precedence: this flag > the `NOVAFABRIC_ENVIRONMENT` env var > the SDK `deployment_environment=` argument; if none is supplied both fields stay absent (read as `unknown`) and the manifest is byte-compatible with earlier capsules. Never inferred from host/branch/namespace. **Distinct from the `env.lock` technical environment** (ADR-0007) — this is a delivery-lifecycle label, not a reproducibility fingerprint. Example: `nova capture --environment production -- python agent.py`
- `--experiment TEXT`, `--variant TEXT`, `--variant-source TEXT` (+ optional `--variant-label TEXT`, `--variant-assigned-at RFC3339`) — **experimental** ([ADR-0116](./decisions.md)). Record which A/B experiment and variant an **external** allocator had active for this run, as the additive optional `variant` block on the capsule manifest (`experiment_id`, `variant_id`, `assignment_source`, plus optional `variant_label`, `assigned_at`). **Record-only:** every field is copied verbatim from what you supply — NovaFabric never assigns, splits, samples, or analyzes variants (that is LaunchDarkly/Statsig/GrowthBook territory, an explicit non-goal), so `--variant-source` (the external assigner, e.g. `launchdarkly`, `statsig`, `upstream-router`) is required with the other two and is never defaulted, and `--variant-assigned-at` is never substituted with the capture time. Precedence: these flags > the `NOVAFABRIC_VARIANT*` env vars > the SDK `variant=` mapping argument, resolved atomically per source (no cross-source mixing). If nothing supplies a block it stays absent and the manifest is byte-compatible with earlier capsules. An incomplete flag set fails before capture starts; incomplete ambient env vars warn and are ignored (never block the workload). Example: `nova capture --experiment exp1 --variant arm-b --variant-source statsig -- python agent.py`
- `--session-id ULID`, `--session-sequence INT` — **experimental** ([ADR-0122](./decisions.md)). Tag the run as one ordered turn of a multi-turn *session* (a conversation or workflow of N otherwise-independent runs), recorded as the additive optional `session_id` / `sequence` back-reference fields on the capsule manifest. `--session-id` must be a ULID (create one with `nova session new`); `--session-sequence` is the zero-based turn index and requires `--session-id`. Precedence: these flags > the `NOVAFABRIC_SESSION_ID` / `NOVAFABRIC_SESSION_SEQUENCE` env vars > the SDK `session_id=`/`session_sequence=` arguments, resolved atomically per source. Absent = a standalone run, byte-compatible with earlier capsules. The `session.json` manifest (`nova session`, below) stays the **authoritative** ordered index; the capsule-side fields are advisory. **Not** the parent/child distributed-run hierarchy (ADR-0039) — that groups the workers of *one* job; a session groups *separate* runs over time. Example: `nova capture --session-id 01HZ8S9K3M4YZ2K7N9DPBYK2W0 --session-sequence 2 -- python agent.py`
- `--mark-provenance` — write a C2PA synthetic-content provenance marker (`c2pa-manifest.json`, with the `c2pa.ai.generated: true` EU AI Act Art.50 disclosure as evidence; it does not mark the output itself) into the capsule when the run produces model output. The marker is written before NovaSeal so it is covered by the capsule signature (ADR-0074). Opt-in; non-blocking. Example: `nova capture --mark-provenance python agent.py`
- `--fast-emit` — install capture hooks **lazily** in the workload subprocess (ADR-0092 slice B). The default path imports every present SDK (`openai`, `mcp`, `requests`, …) at startup purely to patch it — measured at ~717 ms for `openai`, ~340 ms for `mcp`, paid even if the workload never calls them. `--fast-emit` patches each SDK only if/when the workload itself imports it, so unused SDKs are never imported by capture. **Measured (warm-fs, orchestrator):** a compute-only workload **2068 ms → 464 ms (−78 %)**; an `import openai` workload **2223 ms → 1509 ms (−32 %)** — the saving scales inversely with SDK usage. Fidelity is unchanged. Runs in-process (not delegated to the warm daemon). Example: `nova capture --fast-emit python agent.py`
- `--emit-spool` — **experimental** (ADR-0092 slice C). Also write run-boundary EventEnvelope v1 records (`run.start`, `capsule.finalize`) to the local event spool (`$NOVAFABRIC_SPOOL_DIR`, default `$NOVAFABRIC_HOME/spool`) so the resident `novafabric-spool-forwarder` can drain and forward them to the collector tier over NATS JetStream. Off by default; fail-open — an event the spool cannot take (for example 10 000 segments no forwarder has drained) is dropped with a logged warning (`capture.record_dropped`, stream `spool`), never evicting an undrained one. If the spool cannot be set up at all (for example the spool path is a file), emission is disabled for the run with one `capture.emitter_disabled` warning and `disabled_emitters` in `capture-health.json`, and the capture continues; **edge-keyless** — signing happens at the hub, not here (hub-sign default). Runs in-process (not delegated to the warm daemon). Example: `nova capture --emit-spool python agent.py`

  **Byte bound — experimental.** `NOVAFABRIC_SPOOL_MAX_MB` (MiB, default `256`, minimum `16`; there is no unbounded value) caps the committed segments in the spool directory, with either spool backend. Before a write that would cross it, segments the forwarder's `checkpoint.json` acknowledges are evicted, oldest first. If only unforwarded segments are left, the new event is dropped: counted in `SpoolSink.dropped` and on the run's capture recorder (stream `spool` in `capture-health.json`), and logged as `capture.record_dropped` with `reason: spool_full_bytes` (one `WARNING` per minute, the rest at `DEBUG`). An unforwarded segment is never evicted and the workload is never blocked. A value that is not a whole number of at least 16 raises `SpoolSizeConfigError` when the sink is built; `nova capture` then logs `capture.spool_config_invalid` and runs without spool emission. A free-disk-space floor is **planned**, not built.
- `--emit-otel-genai` — **experimental** (NF-032, [ADR-0098](./decisions.md)). After capture, emit the run outward as OTel GenAI `gen_ai.*` spans (OTLP-shaped JSON) to `<capsule>/otel-genai-spans.json`: a root `invoke_agent` span plus a `chat` client span per model call and an `execute_tool` span per tool call. Every span carries `novafabric.mapping_version` and an honest `novafabric.semconv_maturity` (`stable` on LLM client spans, `development` on agent/tool spans — OTel GenAI agent spans are Development-status). **Severity projection (experimental, ADR-0127 P4):** a `chat`/`execute_tool` span whose record carries a `log_level` also gets `novafabric.severity_number` + `novafabric.severity_text` (OTel logs `SeverityNumber` scale: `debug`→5/`DEBUG`, `info`→9/`INFO`, `warn`→13/`WARN`, `error`→17/`ERROR`; vendor-namespaced because OTel defines no span-level severity attribute). No level recorded → neither attribute (never defaulted to `INFO`). A call recorded as `error`, `timeout` or `denied`, and a run recorded as `failure` or `aborted`, sets the span status to `STATUS_CODE_ERROR` with that word (never the recorded error text). A call or run recorded as `partial` has no OTel status, so its span carries `novafabric.outcome: partial`; OTLP ingest then does not record it as `success`, and other consumers may not read the attribute. Additive; runs in-process. Example: `nova capture --emit-otel-genai python agent.py`
- `--capture-content` — **opt-in** (NF-033). With `--emit-otel-genai`, include request messages in the emitted spans, routed through the ADR-0009 secret-redaction gate and size-bounded (ADR-0021 span cap). Off by default — spans carry no message/choice content unless this is set.
- `--capture-media` — **experimental, opt-in** ([ADR-0125](./decisions.md)). Store the bytes of multimodal message parts on model calls (inline base64 images/audio/documents — Anthropic `source.type: base64` blocks, OpenAI `image_url` data-URLs and `input_audio`) **content-addressed** in the capsule blob store at `outputs/<sha256>.<ext>` (deduplicated; bounded per part, default 10 MiB, `NOVAFABRIC_MEDIA_MAX_BYTES` override; a value that is not a whole number of bytes warns and the default applies) and list each blob as an `Artifact` in the sealed manifest. **Off by default** (ADR-0021 §4 privacy-by-default): the part is always rewritten to a `media` reference block — IANA `media_type`, `sha256:<hex>` `content_hash` over the raw bytes, `byte_size` — and without this flag the bytes are discarded after hashing (`blob_ref: null`, reference-only). Inline base64 never lands in `model-calls.jsonl` either way; URL-referenced media is never fetched. `nova validate` re-hashes every captured blob against its recorded `content_hash` (tamper ⇒ validation fails); read back with `nova media list`. Example: `nova capture --capture-media -- python vision_agent.py`
- `--masker NAME` — **experimental** ([ADR-0135](./decisions.md)). Enable a registered PII masker for this capture, by `novafabric.maskers` entry-point name or dotted import path (repeatable). Custom maskers run **after** the built-in ADR-0009 secret scanner — built-ins always run and can never be disabled by a plugin — and every mask is attributed in `redaction-proof.json` (`masker_findings[]`). Fail-closed: a masker that raises (`SystemExit` and `KeyboardInterrupt` included), hangs or returns an invalid value redacts the field (recorded in `masker_errors[]`) and never blocks the workload; a masker that cannot be loaded, one that exits while loading included, aborts capture *before* the workload runs. Ctrl-C is still an interrupt. If the masking step itself fails, the workload keeps its exit code and every file the maskers were to read (event streams, `env.lock`, `outputs/`, `inputs/`, `lineage.jsonl`) is replaced by a `[novafabric: <file> withheld — masking failed]` line, one `masker_errors[]` entry each; `nova validate` then reports the structured files among them as invalid. The same applies to `nova experiment run`, whose item is then not scored if its output was withheld. Releases v0.59.0 to v0.121.0 kept those files unmasked instead. Example: `nova capture --masker novafabric-email python agent.py`
- `--masking-config PATH` — **experimental** (ADR-0135). Path to a `masking.yaml` describing the custom masking pipeline (masker order, per-masker `timeout_ms`, `max_input_bytes`, `on_error: redact|drop`, opaque `config`). Defaults to `.novafabric/masking.yaml` when that file exists. Absent config or `enabled: false` ⇒ capture behaves exactly as ADR-0009 today, byte-for-byte. A named file that is unreadable, not UTF-8, invalid YAML or nested too deeply to parse aborts capture with exit 2 before the workload starts. Schema: `schemas/masking-config.schema.json`. See the [developer guide](developer-guide.md#writing-a-custom-pii-masker-adr-0135--experimental) for writing a masker.

  **Which other capsules are masked.** `nova replay --mode mocked` and `--mode intervention` (also when `nova session replay`, `nova diagnose` or the server run them) and `nova experiment run` read `.novafabric/masking.yaml` from the working directory of their own process, as `nova capture` does. A server replay therefore uses the server's own config, from the directory the operator started the server in, and never takes one from a capsule or a request. `--masker` and `--masking-config` are `nova capture` flags only. A config or masker that cannot be loaded, or a config that is present but unusable (a directory, a dangling or looping link, an unreadable `.novafabric/`), exits 2 before the command runs. A replay never loads a config or masker module from the capsule it replays. `novacap` ([warm capture daemon](#warm-capture-daemon-experimental-adr-0092-linux-only)) does not send a directory that has the file to the daemon: it runs `nova capture --no-daemon` there. **Still not masked:** the capsules written by framework adapters, the `@agent` decorator and OTLP trace ingest; the `replay_result.yaml` of `forensic`, `semantic`, `exact` and `--dry-run` replays; and the experiment record, which quotes no output. The built-in secret rules still run on the capsules, but a value only your masker would catch is stored as it is.
- `--pii-subject ID` — **experimental** (ADR-0314). Names the data subject this run's PII belongs to. Detected PII (the cap-001 regex detector: email addresses; phone numbers only in the North American 3-3-4-digit form, with an optional `+1`, so `+44 20 7946 0958` is not detected; person names written as two capitalised ASCII words of three or more letters, so `José García` or `Li Na` is not detected) and every literal, case-sensitive occurrence of `ID` in the capsule's text targets are replaced by AES-256-GCM envelope tokens (`[NFPII:v1:…]`, `schemas/pii-envelope.schema.json`) under the subject's DEK in `$NOVAFABRIC_HOME/dek.db`; each one is listed in the capsule's `redaction_manifest.json`. [`nova pii erase ID`](#nova-pii-erase-subject_id) then makes them permanently unreadable. Only the Python reader in `novafabric.pii.envelope` (`render_value`, `read_capsule_file`) renders `[erased]`; `nova diff`, `nova search`, the API and the dashboard display the stored `[NFPII:v1:…]` token, which nobody can open once the DEK is gone. Requires `NOVA_PII_PEPPER` (capture refuses to start without it). If the DEK cannot be created, the PII is masked (`[REDACTED:…]`) and a `masker_errors[]` entry is recorded — never stored in plaintext; the workload is never blocked. Text that is not UTF-8 (Latin-1, for example) is protected byte-for-byte, and a match written straight after CJK or accented letters is protected (releases up to v0.107.0 skipped both, leaving the PII in plaintext). A structured file (`env.lock`, `capsule.yaml`, `file-effects.json`) that parses to a single string is protected line by line as text, not skipped. A JSON number in an event stream (`*.jsonl`) whose text equals `ID` (`--pii-subject 4815162342` and `"customer_id": 4815162342`) is protected too and becomes a token string; other numbers, and numbers in `capsule.yaml` / `file-effects.json`, keep their type. Not covered: binary artifacts (with NUL bytes) and oversize ones, media blobs, in-process (adapter/decorator) capsules, and the `redaction-proof.json` whole-file `hash_before` of the ADR-0009 scanner. Also not covered: an `ID` shorter than 4 characters (never searched literally); a match written straight after or before an ASCII letter or digit (`ID` inside `user-42x`); object keys and non-string values in the structured streams (`*.jsonl`, `capsule.yaml`, `env.lock`), apart from that `*.jsonl` number; and file and directory names under `inputs/` and `outputs/`. File names also appear unchanged in each `redaction_manifest.json` field path. All of these stay in plaintext and `nova pii erase` does not affect them. Without `--pii-subject` nothing is encrypted.
- `--require-replayable` — **experimental**. After the capsule is written, exit `4` unless its `replayability.json` says a strict mocked replay would serve every recorded call (`replayable: full`): it fails when strict replay would refuse (`CapsuleNotReplayable`, `ModelSurfaceNotServable`, `ToolSurfaceNotServed`, `ToolOverrideUnenforceable`) and also when it would start but not serve a call (a `record.tool` result not recorded at the `standard` capture level, a tool on a transport replay does not intercept, a model-host metadata call, or a model call counted in `capture-health.json` as not recorded). It never stops the workload: the workload runs and the capsule is finalized first. A workload that exited non-zero keeps its own exit code. Example: `nova capture --require-replayable -- python agent.py`. See [Replayability at capture time](architecture/replay-modes.md#replayability-at-capture-time-experimental).

Use `--` to separate `nova capture` options from commands that contain flags:

```bash
nova capture -- python script.py -v --config cfg.yaml
```

The capsule is written to `<output-dir>/<ulid>/`. On exit (success or failure),
all artifacts are finalized and secret-scanned before the process returns.

Output:
```
✓ Capsule written: ~/.novafabric/capsules/01HXAY7M5JZ8R7K4P9DPBYK2WX  (run_id=01HXAY7M5JZ8R7K4P9DPBYK2WX)
✓ replay: strict mocked replay would serve every recorded call (2 model, 1 tool)
```

The `replay:` line (experimental) comes from the capsule's `replayability.json`: what a
strict `nova replay` would do with it, classified at capture by the replay's own rules.
A capsule that would not replay fully says why, for example
`! replay: strict mocked replay would refuse -- 3 model calls not servable (mistral: 3
(api.mistral.ai)) (see nova replay --dry-run)` or `! replay: strict mocked replay would
start, but not every recorded call is served -- 2 tool calls whose payload was not
recorded (add) (see nova replay --dry-run)`. It is a report and changes no exit code
unless `--require-replayable` is passed. A capture delegated to the warm daemon
(`novacap`) writes the same file but does not print the line.

Exit code mirrors the wrapped command's exit code, with two exceptions that
NovaFabric produces itself: `124` when the workload exceeded its wall-clock
deadline, and `127` when the workload **never started** (the command does not
exist, is not executable, or the runner could not launch it). A capsule is
written in every case, including both of those — the attempt is evidence.
A `local` workload ended by a signal makes `nova capture` exit `128+signal` (a
`SIGKILL` is `137`), as a shell would; the capsule's `exit_code` records it as the
negative signal number (`-9`), apart from a program that itself exited `137`.
Such a run, and a batch job its scheduler reports as killed, is recorded
`status: aborted` with `error.type: KilledBySignal`. A run stopped at its deadline
(`exit_code: 124`) is `aborted` with `error.type: Timeout`. Releases up to v0.122.0
recorded both as `failure`. For `lsf` (**experimental**: not tested on a live
cluster), "killed" means `bjobs -o exit_reason` gives a `TERM_*` reason; an exit
code above 128 alone stays `failure`.
With `--require-replayable` (experimental), a workload that exited `0` but whose
capsule is not fully replayable exits `4`, after the capsule is written.

Because a real program can also exit `127`, the code alone cannot tell the two
apart, so the never-started case prints an extra line naming the reason:

```
✗ Workload never started: command not found: my-agnet
✗ Capsule written: ~/.novafabric/capsules/01HXAY7M5JZ8R7K4P9DPBYK2WX  (run_id=01HXAY7M5JZ8R7K4P9DPBYK2WX)
```

The capsule says the same thing: its `error` block carries
`type: WorkloadNotStarted` and the runner's reason as `message`, instead of the
`NonZeroExit` / "Command exited with code 127" it records for a program that ran
and failed. The local runner says `command not found: <name>` only when the name
does not resolve on the workload's `PATH`; any other launch failure (for example
a script whose shebang interpreter is missing) keeps the operating system's own
wording.

**Observation log levels (ADR-0127 — experimental).** Every record in
`model-calls.jsonl` / `tool-calls.jsonl` may carry an additive optional severity
trio: `log_level` (`debug | info | warn | error`, lower-case), a secret-scanned
one-line `status_message`, and a `log_level_source` provenance
(`framework | span-status | adapter | user`). The level is a **stored forensic
attribute** — written once at capture, never acted on (no alerting, paging,
retrying, or blocking). Producers normalize framework names before writing
(`WARNING` → `warn`, `CRITICAL`/`FATAL` → `error`, `TRACE` → `debug`); an
out-of-domain value is rejected at write, and a record without the fields is
byte-identical to today — old capsules stay valid and read identically, with a
missing `log_level` read as `info` by filters (absence is preserved, never
back-filled). The OTLP trace import (server `/api/otlp/v1/traces`) maps a span
that reported `STATUS_CODE_ERROR` to `log_level: error` with
`log_level_source: span-status`, and (**experimental**, ADR-0127 P4 inbound) consumes the
OTel `SeverityNumber` carried by `novafabric.severity_number`/`novafabric.severity_text`
span attributes (as written by `--emit-otel-genai`) or by a span event's
`severityNumber`/`severityText`: 1–8 → `debug`, 9–12 → `info`, 13–16 → `warn`, 17–24 →
`error`, so a level survives an export→import round trip. The most severe of span status
and severity wins (span status keeps a tie); a severity-decided level records
`log_level_source: adapter`. Out-of-range or non-integer severity is ignored — never
guessed — and stays under `otlp.unmapped`. Filter recorded levels offline with
`nova query --where 'log_level >= warn'` (severity-ordered, ADR-0129). Python
capture API: `novafabric.capture.log_level` (`normalize_log_level`,
`resolve_log_level` — most-severe source wins, provenance recorded).

**Automatic capture hooks.** During `nova capture`, the following SDK calls are
recorded automatically when the corresponding library is importable:

| SDK | What is captured | File |
|---|---|---|
| `openai` | chat completion calls | `model-calls.jsonl` |
| `anthropic` | messages calls | `model-calls.jsonl` |
| `httpx` | requests to URLs in the URL registry (default: OpenAI, Anthropic, Cohere, Together, Mistral, Replicate) | `model-calls.jsonl` |
| `requests` | same registry — covers LangChain, LlamaIndex REST adapters, `boto3`/Bedrock, and any SDK that ships over `requests` | `model-calls.jsonl` |
| `mcp` (Model Context Protocol) | every `ClientSession.call_tool` invocation | `tool-calls.jsonl` (transport=mcp, full envelope) |
| `requests`/`httpx`/`aiohttp`/`urllib3` | requests to URL-registry-classified hosts also get a `NetworkEvent`; requests to other hosts are not recorded | `network_events.jsonl` |
| third-party plugins | any class registered under the `novafabric.hooks` entry-point group | per the plugin's contract |

If a library isn't installed, the corresponding hook is silently a no-op. No
configuration needed.

The capsule also carries event streams written by the in-capture `EventRecorder`
when the corresponding events occur: `network_events.jsonl` (HTTP),
`file_events.jsonl` (file operations), and `human_approvals.jsonl` (approval
gates). The capsule manifest references each stream (`network_events_ref` etc.)
only when it is non-empty.

**Third-party plugins (experimental, v0.5.x).** Any Python package that
declares a class under the `novafabric.hooks` entry-point group is auto-discovered
at capture time. A failing plugin is isolated and logged — it cannot break the
built-in hooks. See [`docs/integrations/writing-a-hook-plugin.md`](integrations/writing-a-hook-plugin.md)
for the contract; the strategic context is RFC-0001.

**Customizing the URL registry (v0.5.x).** The wire-level hooks (`httpx`, `requests`) classify outbound URLs against a YAML registry vendored at `src/novafabric/capture/hooks/url_registry.yaml`. The registry is extended automatically at call time by `OLLAMA_BASE_URL` (langchain_ollama) and `OLLAMA_HOST` (ollama SDK) — non-default Ollama ports are captured without any manual configuration. For other private endpoints or providers, drop a replacement file at `~/.novafabric/url_registry.yaml`:

```yaml
schema_version: "0.1.0"
patterns:
  - match: "internal-llm.example.com"
    gen_ai_system: "internal-prod"
    transport: "http"
  - match: "api.openai.com"
    gen_ai_system: "openai"
    transport: "http"
```

Since ADR-0324 (**experimental**) a call to a registry host made outside an SDK call is also recorded with its response body and served by mocked replay from those bytes (generic wire; see [replay modes](architecture/replay-modes.md)), so adding a host here also makes it replayable. For such a call the model name (`gen_ai.response.model`; otherwise it mirrors the request), the token counts (`gen_ai.usage.*`, `nova.usage`) and the finish reason are read from the recorded response when it has the Anthropic Messages, OpenAI Chat Completions or Gemini `generateContent` shape, buffered or SSE (**experimental**; for Gemini also the JSON-array stream, without the finish reason); `nova cost estimate` prices those counts, using the requested model when the catalog has no entry for the reported one. A `gzip` or `deflate` stream is decompressed for the record and replayed as plain text, without `content-encoding`. Other shapes, a body that was not recorded (recording off; a `br` or `zstd` stream read over `httpx`) and counts the provider did not send (a stream without `stream_options.include_usage`, or abandoned before its end) are left out of `nova.usage`; the `gen_ai.usage.*` scalars, which every record must hold, stay 0. Gemini and Vertex requests name the model in the URL path, so `gen_ai.request.model` is read from there when the body has none. Gemini counts are copied as sent: `output_tokens` is `candidatesTokenCount`, which does not include the thinking tokens in `reasoning_tokens`. `nova api-proxy` reads Gemini replies the same way. A user-override file **replaces** the vendored default — copy the entries you still want from the default before editing. To override per-invocation, set `NOVAFABRIC_URL_REGISTRY=/abs/path/to/registry.yaml`. Per RFC-0001 §"Adoption / migration plan," merge semantics for overrides are deferred to v0.6 with a dedicated ADR.

**MCP capture (v0.5).** Each `call_tool` invocation produces a `tool-calls.jsonl`
record with `transport: "mcp"` and a complete `mcp` sub-object:

```json
{
  "transport": "mcp",
  "tool_name": "read_file",
  "mcp": {
    "server_name": "filesystem",
    "server_version": "1.0.0",
    "method": "tools/call",
    "request_id": "01KR4...",
    "envelope": {"jsonrpc": "2.0", "id": "01KR4...", "method": "tools/call",
                 "params": {"name": "read_file", "arguments": {...}}},
    "response_envelope": {"jsonrpc": "2.0", "id": "01KR4...", "result": {...}}
  },
  "status": "success",
  ...
}
```

The hook captures at the `ClientSession.call_tool` boundary (`experimental`, v0.5;
tested in `test_mcp_proxy.py`). For uninstrumented agents (Claude Desktop, Cursor,
Continue, third-party SDKs that do not import the Python `mcp` package), use
`nova mcp-proxy` below.

---

### nova session (experimental, ADR-0122)

Group N otherwise-independent runs into one multi-turn **session** — a
conversation or workflow whose turns are separate `nova capture` invocations.
A session is a local, content-addressed `session.json` manifest
(`$NOVAFABRIC_SESSION_DIR`, default `$NOVAFABRIC_HOME/sessions/<session_id>/`)
that references each member capsule by relative path + sha256 of its
`capsule.yaml`. It copies no capsule data and **never writes a member capsule**
(one capsule = one writer). Schema: `schemas/session-manifest.schema.json`.

**Not the parent/child hierarchy** (ADR-0032/0039): parent/child groups the
WORKER capsules of *one* distributed job; a session groups *N separate runs*
performed in sequence. The two compose — a session member may itself be a
distributed-run PARENT capsule.

```bash
# Create a session, capture its turns, group them
SID=$(nova session new --kind conversation)
nova capture --session-id "$SID" --session-sequence 0 -- python agent.py "hello"
nova capture --session-id "$SID" --session-sequence 1 -- python agent.py "and then?"
nova session add "$SID" "$NOVAFABRIC_HOME/capsules/<run-id-turn-0>"
nova session add "$SID" "$NOVAFABRIC_HOME/capsules/<run-id-turn-1>"

nova session list                 # all sessions: kind, member count, created
nova session reindex              # (re)build the fast SQLite session index
nova session show "$SID"          # ordered turns + aggregate stats
nova session show "$SID" --json   # machine-readable: members + stats

nova session replay "$SID"        # replay every turn in order (mocked)
nova session replay "$SID" --mode forensic --json
nova session replay "$SID" --from 1 --to 2 --turn-mode 2=forensic
nova session replay "$SID" --dry-run   # plan only: nothing executed or written

# Carry the session + its member capsules to another machine
nova session export "$SID" -o session.zip
nova session verify-bundle session.zip       # offline, exit 1 on any problem
nova session import session.zip --session-dir /elsewhere/sessions
```

Subcommands:

- `nova session new [--kind conversation|workflow|custom] [--user REF]` —
  create an empty session manifest; prints the new `session_id` (a ULID) on
  stdout, script-friendly. `--user` is an opaque, redaction-safe actor
  reference (use a hash or handle, never a raw identifier).
- `nova session add <session_id> <capsule>` — append a capsule (directory path,
  or a run_id under the default capsule directory) as the next ordered member;
  auto-assigns `sequence`, records the content-addressed `capsule_ref`, copies
  `started_at`. `--role TEXT` labels the member (e.g. `user-turn`). A finalized
  session refuses adds unless `--reopen` is passed. Adding the same run twice
  is rejected. Every command that takes a `<session_id>` (`add`, `show`,
  `export`, `replay`) exits 1 when the id is not a ULID, or when that
  directory's `session.json` declares a different `session_id` (for example a
  copied session directory).
- `nova session list [--json] [--rebuild-index]` — enumerate sessions, newest
  first. **Experimental (ADR-0122 P3):** served from the local SQLite session
  index (`<sessions-root>/.session-index.sqlite`) when it is fresh — every
  indexed manifest's `(mtime, size, inode)` still matches disk, checked by
  `stat` without parsing any manifest or touching any capsule directory. A
  missing, stale, corrupt (including a row whose values the reader cannot
  decode), or wrong-version index falls back to the
  directory scan (identical output) and, for stale/corrupt, prints a hint on
  stderr to rebuild. `--rebuild-index` rebuilds first. The index and the
  scan use the same entry filter (a symlinked session directory is skipped
  by both), and a listing opens the index read-only — it never creates it.
- `nova session reindex [--json]` — **experimental (ADR-0122 P3).**
  (Re)build the session index from the `session.json` manifests (a corrupt
  or foreign-version file is discarded and recreated). The index is a
  rebuildable cache — the manifests stay authoritative; `new`/`add`/`import`
  refresh an existing index row write-through but never create an index.
  WAL journal + busy timeout; safe to run concurrently.
- `nova session export <session_id> -o PATH [--capsule-dir PATH] [--json]` —
  **experimental (ADR-0122 P4).** Write the session and every member capsule
  as one ZIP: `session.json` byte-for-byte, `capsules/<run_id>/…`, and a
  digest index `session-bundle.json` (`artifacts[]` sha256 list +
  `manifest_hash`, the same recipe as an Evidence Bundle; per-member
  `capsule_hash` is the Evidence Bundle Merkle root). Deterministic: sorted
  entries, pinned timestamps/permissions, no wall-clock field — the same
  session gives byte-identical archives. Refuses an empty session, a
  `missing`/`tampered` member, a symlink inside a capsule (re-checked when
  each file is opened), or a non-ULID `run_id`; writes atomically (no partial file). **Unsigned** — for signed
  evidence run `nova export-evidence` on each member capsule.
- `nova session verify-bundle <bundle.zip> [--json]` — **experimental
  (ADR-0122 P4).** Offline verification: every listed digest recomputed,
  unlisted files rejected, `session.json` digest and ordering re-checked,
  each member's `capsule.yaml` matched to its `capsule_ref` and its Merkle
  root recomputed. Unsafe archive member names (`..`, absolute, backslash,
  drive letter), symlink entries, duplicates, entries expanding more than
  100x (when over 1 MiB — a zip-bomb guard), and entry-count / byte
  ceilings are refused before extraction completes; extraction counts the
  bytes actually inflated. A non-ULID `session_id`, a malformed
  `capsule_ref`, or a `session.json` with no members (export never writes
  one) is reported as a problem. Exit 1 on any problem. A pass
  shows the bundle is self-consistent, not who made it: the bundle is
  unsigned, and the output says so.
- `nova session import <bundle.zip>` — **experimental (ADR-0122 P4).** Verify,
  then place the session at `<sessions-root>/<session_id>/` with its members
  under `capsules/`, where `show` and `replay` resolve them (still
  digest-gated). Nothing is written unless verification passes; the
  destination must be a direct child of the sessions root; never
  overwrites an existing session.
- `nova session show <session_id> [--json] [--capsule-dir PATH]` — the ordered
  turns with per-member integrity (`ok` / `missing` when the capsule was
  deleted or moved / `tampered` when `capsule.yaml` no longer matches the
  recorded hash, is a symlink or cannot be read — reported, never fatal, never
  silently repaired) plus
  aggregate stats: turns, resolved/missing/tampered counts, summed duration,
  summed `usage_totals` tokens, and summed **recorded** `nova.cost` amounts by
  currency (written at capture, never recomputed). `--capsule-dir` is an extra
  base searched as `<dir>/<run_id>` for members whose recorded path moved.
  A total that only some members recorded is printed as
  `at least N, from X of Y members` (works today); `--json` `stats` carries
  `duration_reported_members`, `tokens_reported_members` and
  `cost_reported_members`. A member counts for cost when any of its model calls
  has a recorded cost.
- `nova session replay <session_id> [--mode forensic|mocked|semantic|exact]
  [--on-divergence stop|continue] [--continue-past-refusal] [--json]
  [--output-dir PATH] [--capsule-dir PATH] [--from SEQ] [--to SEQ]
  [--turn-mode SEQ=MODE]... [--dry-run]` — **experimental,
  [ADR-0123](./decisions.md) P1 + P5.** Replay every member
  capsule in ascending `sequence` order by invoking the **existing**
  single-capsule replay engine (the four ADR-0005 `--mode` values: replay mode
  `mocked`, the default, or capsule check `forensic`, `semantic`, `exact`)
  once per turn — no new replay mode, no bypass of the inherited
  mutating-tool/secret-gate defaults (ADR-0012). Each turn produces its own
  replay capsule under `--output-dir` (default `$NOVAFABRIC_HOME/replays`), and
  the session gets one `SessionReplayResult` record
  (`schemas/session-replay-result.schema.json`): ordered per-turn verdicts
  (`reproduced` / `diverged` / `refused`) plus one `whole_session_verdict`.
  Honesty rules: a `missing` or `tampered` member (same resolution as
  `session show`) is a hard per-turn **refusal**, and so is a member whose
  recorded streams or `replay.yaml` are a link, FIFO, unreadable or
  unparseable (the `capsule.yaml` digest does not cover them; the turns
  already replayed stay in the record), halting the session unless
  `--continue-past-refusal` (the override is logged into the result); a soft
  divergence (the re-executed turn exited non-zero, or an `exact`-mode
  precondition failed → refusal) halts under the default
  `--on-divergence stop` and may be continued past with
  `--on-divergence continue`; turns after a halt are absent from the record,
  never marked `skipped`; a session with sequence gaps, or an empty session,
  refuses outright. Exit code is 0 only when the whole-session verdict is
  `reproduced`. **P5 (experimental):** `--from`/`--to` (inclusive; one bound
  extends to the session edge) replay one contiguous slice, recorded as the
  optional `range` field so the verdict is read as covering a slice;
  `--turn-mode SEQ=MODE` (repeatable) pins a per-turn mode (ADR-0123 D6),
  recorded in each turn's `effective_mode` and in the optional
  `turn_mode_policy` field — a pin for a turn that is absent or outside the
  slice is refused, never silently ignored; `--dry-run` prints the plan
  (turn order, per-turn effective mode, member integrity, and each turn's
  recorded tool calls classified by the inherited per-capsule policy:
  mock/allow/deny/live counts and how many are mutating) and executes and writes
  nothing (`exact`-mode preconditions are only checked on execution).
  *Still future design (planned): content-addressed state-seam verification
  between turns (P2 — so a slice's first turn replays from its captured
  inputs), the composed session attestation + `--attest` (P4), and the
  session-wide cost ceiling.*
  `cost_unpriced_calls` counts the members' model calls with no recorded cost; when it
  is not zero the cost total is marked `partial` (works today).

All commands are local-first (no server, no network for
`forensic`/`mocked` replay) and read-only over member capsules.
`--session-dir PATH` on every subcommand overrides the sessions root.

### nova media (experimental, ADR-0125)

Read surface over the **content-addressed media** recorded on a capsule's
model calls ([ADR-0125](./decisions.md)). When a
model call's messages carried inline media (base64 image/audio/document
blocks), capture rewrites each part to a `media` reference block — IANA
`media_type`, `sha256:<hex>` `content_hash` over the raw bytes, `byte_size`,
`redacted`, and (with `nova capture --capture-media`) a deduplicated
`blob_ref` into the capsule's `outputs/` blob store. Schema:
`schemas/media-part.schema.json`.

```bash
nova media list <capsule-dir>          # table: type, media_type, hash, bytes, blob_ref, redacted
nova media list --json <capsule-dir>   # machine-readable, one object per media part
```

Reference-only parts (the default — ADR-0021 privacy-by-default) show
`— (reference-only)` for `blob_ref`: identity is proven by hash without
holding the bytes. Integrity checking is `nova validate`'s job — it re-hashes
every captured blob against the recorded `content_hash` and fails on a
missing or tampered blob. Local-first, read-only, no server.

### nova api-proxy (v0.6.4)

Transparent HTTP proxy that sits between a non-Python LLM client and an
upstream provider, recording every request/response pair as a
`model-calls.jsonl` entry. Implements [ADR-0026](./decisions.md).

Use when the client cannot import Python hooks — Claude Code, Cursor,
Continue.dev, or any Node/Go/Rust agent that uses a `*_BASE_URL` env var.

```bash
# Terminal 1 — start the proxy
nova api-proxy \
  --upstream-url https://api.openai.com \
  --listen 127.0.0.1:8765 \
  --capsule-dir .novafabric/runs/<run-id>

# Terminal 2 — point the client at it
export OPENAI_BASE_URL=http://127.0.0.1:8765
claude ...   # or cursor, or any LLM client that respects BASE_URL
```

Options:
- `--allowed-host NAME` — also answer requests addressed to this host name; repeatable. Other `Host` values and cross-origin requests get 403, as in `nova mcp-proxy` HTTP mode below
- `--upstream-url URL` (required) — upstream LLM API base URL (e.g. `https://api.openai.com`)
- `--listen host:port` — listener address (default: `127.0.0.1:8765`)
- `--capsule-dir PATH` — active capsule directory. Without it: inside a `nova capture` child (where the runner sets `NOVAFABRIC_SPAN_ID`) the capture's capsule `$NOVAFABRIC_CAPSULE_DIR`; otherwise `$NOVAFABRIC_CAPSULE_DIR` is the capsule store root and a fresh ULID capsule is created under it; with neither, under `$PWD/.novafabric/runs/`. A sealed capsule takes no more records, so naming one (with the flag, or as the capture's capsule) exits `2` and writes nothing. Same rules as `nova mcp-proxy`
- `--span-id HEX` — parent OTel span id (16 hex chars); falls back to `$NOVAFABRIC_SPAN_ID`
- `--upstream-timeout FLOAT` — timeout in seconds for each upstream read, not for the whole call (default: `60.0`); connecting gives up after at most 5 s per upstream address

The proxy performs base-URL-override only — no TLS MITM, no local CA. Both
streaming (`text/event-stream`) and non-streaming responses are captured. A request
that asks for a stream (`"stream": true` in its JSON body, or `alt=sse` in its query)
is relayed as the upstream sends it, so the client sees tokens as they arrive; its
record is written when the stream ends, and a stream that did not run to its end is
flagged `io.novafabric.stream_complete: false`. Every other answer is sent whole.

A request body over 32 MiB is refused with `413`, and an unusable `Content-Length`
with `400`; nothing is forwarded or recorded.

Unless the proxy records into the capsule of an enclosing `nova capture`, each record
is secret-scanned and redacted before it is appended (`nova mcp-proxy` does the same).
Credentials in `--upstream-url` are sent upstream as Basic auth and are not printed
or recorded.
A URL that does not parse (no `http://` or `https://`, or a password holding `#`, `/`,
`?` or `[` that is not percent-encoded) is refused and not shown; this holds for
`nova mcp-proxy` too.

---

### nova mcp-proxy (experimental, v0.5.x)

Transparent proxy that sits between an MCP client and an upstream MCP
server, recording every `tools/call` request/response pair into the active
capsule. Implements ADR-0015 §Secondary. Stdio mode (the default) spawns the
upstream server; HTTP mode (`--listen`, `--upstream-url`) forwards to an upstream
HTTP MCP server.

```bash
# stdio mode
nova mcp-proxy -- npx -y @modelcontextprotocol/server-filesystem /tmp

# HTTP mode
nova mcp-proxy --listen 127.0.0.1:8765 --upstream-url http://upstream-mcp.internal:9000/mcp
```

Options:
- `--listen host:port` — HTTP mode: bind a TCP listener; requires `--upstream-url`, and a trailing command is refused
- `--upstream-url URL` — HTTP mode: the upstream MCP server URL
- `--allowed-host NAME` — HTTP mode: also answer requests addressed to this host name; repeatable. Other `Host` values and cross-origin requests get 403 (loopback names and the `--listen` host are answered; a network bind also answers IPv4 addresses)
- `--capsule-dir PATH` — active capsule directory (see below)
- `--span-id HEX` — parent OTel span id (16 hex chars); falls back to `$NOVAFABRIC_SPAN_ID`, then to sixteen zeros. Any other value is refused

Arguments are checked before a capsule is created, so a refused invocation leaves none
behind. Exit codes: 2 for a usage error or a capsule directory that cannot be created; 127
when the upstream command does not exist (126 when it is not executable); 1 when the
`--listen` address cannot be bound. Otherwise stdio mode exits with the upstream server's
exit code.

In HTTP mode an SSE answer (`text/event-stream`) is relayed to the client as it
arrives, so progress notifications and the response are not held back until the
server closes the stream; a JSON answer is sent whole. Headers such as
`Mcp-Session-Id` and `Authorization` cross the proxy. A `tools/call` is recorded
once its answer ends. If no JSON-RPC response to it arrived, the record says why:
status `timeout` (`UpstreamTimeout`) when the upstream sent nothing for 60 s, or
status `error` with `UpstreamError` (the upstream failed), `ClientDisconnected`
(the client hung up), `NoResponse` (the answer held no response) or `HttpError` (an
HTTP error status with no JSON-RPC body). The 60 s is an idle limit per read, not a
limit on the call: a tool that runs longer must send progress notifications, or the
proxy cuts the stream. Only POST is proxied: a GET (a server-initiated stream) or
DELETE (ending a session) gets `501`. A request body over 32 MiB is refused with
`413`, and an unusable `Content-Length` with `400`.

Which capsule it records into: `--capsule-dir` if given; inside a `nova capture` child (the runner
sets `NOVAFABRIC_CAPSULE_DIR` **and** `NOVAFABRIC_SPAN_ID`) the capture's own capsule; otherwise
`NOVAFABRIC_CAPSULE_DIR` is the capsule store root, as for `nova capture`/`query`, and a fresh ULID
capsule is created under it (it was once used as the capsule itself, writing streams into the store
root); with neither, a fresh capsule under `$PWD/.novafabric/runs/`. A sealed capsule takes no more
records, so naming one (with the flag, or as the capture's capsule) exits `2` and writes nothing.

In stdio mode, a `tools/call` still without a response when the session ends (the
server exited, or the call was cancelled) is recorded with status `error`,
`NoResponse`. After the server exits the proxy waits up to 10 seconds for its last responses to
be forwarded and recorded. If it is still behind then (a client that stopped reading, say), it
logs a capture failure on stderr and records no pending call as unanswered, so a call can be
missing from the capsule.

With an explicit capsule:

```bash
nova mcp-proxy --capsule-dir .novafabric/runs/01HX.../ -- /usr/local/bin/my-mcp-server --flag
```

**Claude Desktop integration.** Replace the upstream server's entry in
`claude_desktop_config.json` with a proxy invocation:

```json
{
  "mcpServers": {
    "filesystem": {
      "command": "nova",
      "args": [
        "mcp-proxy",
        "--capsule-dir", "/Users/me/.novafabric/runs/01HX...",
        "--",
        "npx", "-y", "@modelcontextprotocol/server-filesystem", "/tmp"
      ]
    }
  }
}
```

Records emitted by the proxy use the same `tool-calls.jsonl` schema as the
client-wrapper hook, plus `extensions["io.novafabric.capture_method"] = "proxy"`
and `extensions["io.novafabric.mcp_protocol_version"]` (sniffed from the
upstream's `initialize` response). Verbatim JSON-RPC envelopes — request and
response — are recorded; the proxy never rewrites bytes.

**Status: experimental.** `resources/read`, `prompts/get`, and
`sampling/createMessage` are forwarded but not recorded. Multi-upstream routing and
config files are out of scope — one proxy invocation per upstream server.

---

## Collector buffer operations (experimental, v0.51.0, ADR-0020)

### nova collector rebuild

Rebuild the downstream store by replaying the durable JetStream event buffer
from offset 0 — the SPK-COL-1-proven recovery path (byte-equal rebuild,
per-run order preserved, RF1 broker-restart safe). Requires
`pip install novafabric[scale]` (nats-py).

```bash
nova collector rebuild --target ./rebuilt
nova collector rebuild --target ./rebuilt --stream NOVA_EVIDENCE \
    --subject "nova.evidence.>" --report rebuild-report.json
```

Options:
- `--target DIR` — directory to materialize per-run JSONL partitions into (required)
- `--nats-url URL` — broker (default: `$NOVA_NATS_URL` or `nats://localhost:4222`)
- `--stream NAME` — JetStream stream (default: `$NOVA_NATS_STREAM` or `NOVA_EVIDENCE`, the stream `novafabric-spool-forwarder` publishes to)
- `--subject FILTER` — subject filter (default: `$NOVA_NATS_SUBJECT` or `nova.evidence.>`)
- `--report PATH` — write the `RebuildReport` JSON (per-run sha256 digests, order flags)

Exit codes: 0 — rebuilt, order preserved · 1 — broker unreachable / drain error,
or `--target` already holds `*.jsonl` partitions · 2 — rebuilt but a per-run `seq`
order violation was detected, or a usage error (such as a `--target` inside a sealed
capsule, where nothing is written).

The replay ends when a fetch waits 5 s with no new message. Any other fetch error
(connection closed, JetStream API error) is a drain error: exit 1, nothing written.
Before this fix such an error ended the replay early and a partial rebuild exited 0.

Events without a parseable `run_id` are routed to the `_unattributed`
partition, never dropped. A `run_id` comes from whoever published the event, so it
names a file only when it is one plain file name (`<run_id>.jsonl`); an absolute,
`..`, separator-holding or control-character `run_id` goes to
`_unsafe-<sha256 prefix>.jsonl` inside the target, with the original `run_id` kept
in each record and in the report's `partition_file`. Each partition is created
fresh (never appended, never through a link): rebuild into an empty directory, so a
file holds exactly the events its digest describes. Before v0.107.0 an absolute
`run_id` appended to any `*.jsonl` the user could write (review trust-evidence-07). See also `deploy/collector-arrow/` for the
OTel-Arrow wire profile (31.5 % measured egress reduction).

---

## Warm capture daemon (experimental, ADR-0092, Linux only)

A long-lived per-node daemon that imports `novafabric` once and serves each run
from a fork, eliminating the per-run orchestrator cold-start at fleet scale
(realizes SI-2; extends [ADR-0020](./decisions.md)).
Strictly opt-in — with no daemon running, `nova capture` behaves exactly as before.

### nova daemon start | stop | status

```bash
nova daemon start                  # foreground; bind $NOVAFABRIC_HOME/run/capture.sock
nova daemon start --max-concurrency 128
nova daemon status                 # running / not running
nova daemon stop                   # SIGTERM the running daemon
```

Run `nova daemon start` under a process supervisor (systemd, a Slurm Prolog, or
a Kubernetes DaemonSet). The socket is created mode 0600 under a 0700 directory,
owned by the agent UID; connections from other UIDs are rejected
(`SO_PEERCRED`). There is no network listener. `start` exits `1`, changing
nothing, if the socket's directory is not private to you or something other than
your own socket is at the socket path.

`nova daemon stop` signals the process listening on the socket, identified by the
socket's peer credentials. A `run/capture.pid` left by a daemon that was killed
or crashed is removed and nothing is signalled, since the kernel may have given
that PID to an unrelated process. Releases up to v0.110.0 sent SIGTERM to the
PID in the pidfile whether or not a daemon was behind it.

### novacap \<cmd...\>

Stdlib-only thin client (no `novafabric` import, so ~tens of ms to start). It
forwards the command, cwd, environment and your stdin/stdout/stderr to the daemon.
As with `nova capture`, the workload's stdout and stderr are **captured, not shown**:
they are written to the capsule (`outputs/stdout.txt`, `outputs/stderr.txt`), up to
64 MiB each (the rest is counted in `runner_metadata.stdout_truncated_bytes` /
`stderr_truncated_bytes` and noted in the stream). Earlier docs said the streams
passed through to the terminal; they never did.

```bash
novacap python agent.py
```

If no daemon is reachable, or the daemon refuses the run (`busy`, `bad-op`,
`uid-denied`), `novacap` falls back to `nova capture --no-daemon` with a
one-line stderr warning — it never blocks your workload. A daemon lost *after*
accepting a run exits 1 without re-running the workload. Ctrl-C, or `novacap`
itself being killed or disconnected, cancels the run: the daemon worker passes
the signal to the workload, which gets 10 s to exit before SIGKILL, and the
worker itself is killed only after 15 s, so it is always there to stop the
workload. Once the capsule is being written that 15 s limit no longer applies:
only a second Ctrl-C or SIGTERM ends the worker. For fleet use,
invoke `novacap` as the per-run entry (e.g. the Slurm `srun` wrapper) — that is
where the cold-start saving is realized.

`nova capture` also gains `--daemon/--no-daemon` (default auto): a *plain*
capture delegates to the daemon when one is reachable, but any invocation using
`--runner`, `--runner-option`, `--timeout`, `--asset`, `--mark-provenance`,
`--capture-media`, or `--output-dir` runs in-process so those flags are honored.

**Scope honesty:** the daemon removes the orchestrator's own import cold-start
(measured: `/bin/true` capture 593.9 ms → 209.6 ms, −64.7 % warm-fs). A
nova-instrumented *Python* agent still pays a one-time `sitecustomize` import
inside its own process to install the wire hooks; reducing that is a later slice.
A capsule produced via the daemon is structurally identical to one from a direct
`nova capture`.

---

## MCP supply-chain risk scanner (v0.25.1, E-9)

OWASP LLM Top 10 supply-chain checks for MCP server manifests (ADR-0069).
Both commands parse a JSON or YAML manifest that describes an MCP server and
its exposed tools.

**Reference:** `src/novafabric/cli/mcp_.py`, `src/novafabric/mcp_scanner/`.

### nova mcp scan

Scan an MCP server manifest for OWASP LLM supply-chain risks. The document is a manifest
with a top-level `tools` array, or a saved MCP `tools/list` response (`result.tools`).
Exits 0 if no findings at or above `--threshold`; exits 1 on violations; exits 2 if the
manifest file is not found, cannot be read as UTF-8 text, is not valid JSON/YAML, or has
no `tools` list (a document that was not scanned never reports "0 findings").
`nova mcp risk-report` applies the same rule.

The command reads the file you give it; it does not contact a server. A scan is
**incomplete** when the saved response has a `nextCursor` (later pages are not in the
file) or when an `inputSchema` nests more than 32 levels deep. The reasons are printed
(JSON: `incomplete`), the overall risk level is `UNKNOWN` instead of `LOW`, and
`nova mcp scan` exits 2 unless findings at or above `--threshold` already make it exit 1.
`nova mcp risk-report` marks the report the same way and still exits 0.

The prompt-injection rule reads the tool name, its description, and every `description`
and `title` inside `inputSchema`. The other rules do not read parameter descriptions.

```
nova mcp scan MANIFEST [--threshold {HIGH,MEDIUM,LOW}]
```

| Argument / Flag | Default | Description |
|---|---|---|
| `MANIFEST` | _(required)_ | Path to MCP server manifest (JSON or YAML) |
| `--threshold {HIGH,MEDIUM,LOW}` | `HIGH` | Minimum severity that causes a non-zero exit. Tab-completion available via `nova --install-completion`. |

```bash
# Fail CI on HIGH or above (default)
nova mcp scan mcp-server.json

# Fail on any finding (even LOW)
nova mcp scan mcp-server.yaml --threshold LOW
```

Prints a Rich table with columns: Tool, Category, Severity, Message.
Also prints the overall risk level and total finding count.

### nova mcp risk-report

Generate a structured OWASP LLM risk report for an MCP server manifest.

```
nova mcp risk-report MANIFEST [--format rich|json]
```

| Argument / Flag | Default | Description |
|---|---|---|
| `MANIFEST` | _(required)_ | Path to MCP server manifest (JSON or YAML) |
| `--format` | `rich` | Output format: `rich` (human-readable) or `json` (machine-readable) |

```bash
# Human-readable summary
nova mcp risk-report mcp-server.json

# JSON output for downstream tooling
nova mcp risk-report mcp-server.json --format json
```

JSON output includes per-tool risk scores and per-finding evidence strings.
Exits 2 if the manifest file is not found.

### nova mcp card (experimental, NF-039 / SEP-1649)

Publish and validate the **MCP Server Card** — the SEP-1649 discovery document
an MCP registry or client fetches from `/.well-known/mcp.json` to learn an
endpoint's protocol version, capabilities and auth **without connecting**.

```bash
nova mcp card show                                   # what nova serve publishes
nova mcp card show --json --base-url https://nova.example
nova mcp card validate card.json
nova mcp card validate https://nova.example/.well-known/mcp.json
```

**Generated, never hand-written.** The card is built from the live server
configuration, so it cannot drift from what the server actually does — a
discovery document that has drifted is worse than none, because a client trusts
it precisely for being authoritative.

What it reports:
- `protocolVersion` — MCP `2026-07-28` (the "stateless" release).
- `capabilities` — `tools`, `elicitation`, and `tasks` marked
  `{"extension": true}`. Tasks moved out of core in 2026-07-28; NovaFabric
  *detects and captures* Tasks-bearing messages but does not execute them, and
  the card says so rather than implying execution support.
- `auth` — the auth **actually in force**: `oidc` (with issuer) when OIDC is
  configured, `bearer` for the ADR-0184 local-token default, or `none` when
  `--insecure-no-auth` is set. It reports `none` explicitly rather than omitting
  the block, since silence would invite a client to assume there is some.
- `endpoints` — **only what you tell it**: `nova serve` has no `/mcp` route (the MCP proxy is a
  separate process), so the card lists no endpoint unless `--base-url` names the root where the MCP
  endpoint is served (`<base-url>/mcp`). The card published at `/.well-known/mcp.json` by `nova
  serve` therefore has an empty `endpoints` list. Releases up to v0.107.0 derived
  `http://host:port/mcp` from the server's own address, and reported `bearer` with no issuer for an
  OIDC-enabled server.

`nova serve` publishes the card at `GET /.well-known/mcp.json`, **unauthenticated
by design** — gating a discovery document behind the auth it describes would make
it undiscoverable. It carries only non-secret facts.

Validation is strict about structure and permissive about unknown keys: SEP-1649
is an evolving format, so an unrecognised field is forward-compatibility, but a
missing required field means a client cannot rely on the document.

Exit codes: `0` (valid), `1` (invalid card), `2` (unreadable file/URL).

### nova mcp conformance (experimental, NF-038)

Replay MCP conformance vectors and assert wire compatibility with the
2026-07-28 release.

```bash
nova mcp conformance tests/mcp_conformance/vectors/
nova mcp conformance tests/mcp_conformance/vectors/ --json
```

Each vector pins a wire behaviour against the capture shape it must produce.
They exist because **MCP capture is evidence**: a spec drift that silently
changes what gets recorded fails no ordinary test — the code runs, the capsule
writes, and the damage only appears when someone tries to replay an exchange
months later and the turn structure is gone. On failure the vector's `why`
field is printed, so a reader learns what breaks in the product rather than
just which assertion tripped.

Shipped vectors cover: a two-round SEP-2322 elicitation (rounds 1,1,2,2 under
one exchange id), concurrent interleaved exchanges (grouping must key off
JSON-RPC id, never arrival order), Tasks-as-extension passthrough, and a leg
with no id (which must *not* be captured, since correlating it under a
fabricated id would invent a grouping).

Exit codes: `0` (all passed), `1` (a vector failed), `2` (no vectors found —
a suite with no vectors proves nothing).

The `mcp-conformance` CI lane runs this plus `nova mcp card validate` on every
PR touching `proxy/`, `capture/hooks/_mcp.py`, `mcp/`, or `tests/mcp_conformance/`.

### nova mcp serve (experimental, new in v0.110.0)

Run the read-only [MCP evidence server](integrations/mcp-evidence-server.md) over stdio. An MCP
client starts this command and talks newline-delimited JSON-RPC 2.0 on its stdin and stdout; the
server lists, summarizes and verifies the Run Capsules directly under the `--scope` directories.
Works today, new in v0.110.0; it is not in v0.109.0 or any earlier release.

```
nova mcp serve --scope DIR [--scope DIR ...] [--call-timeout SECONDS]
```

| Flag | Default | Description |
|---|---|---|
| `--scope DIR` | _(required)_ | A directory whose direct child directories are capsules, for example `~/.novafabric/capsules`. Repeat for more than one (at most 16). There is no default scope. |
| `--call-timeout SECONDS` | `60` | New in v0.111.0; not in v0.110.0. Wall-clock limit of one tool call (more than 0, at most 3600). A call over the limit is answered with a `timeout` error and its result is discarded; new tool calls get `busy` until it finishes. |

```bash
# From a checkout of main
uv run nova mcp serve --scope ~/.novafabric/capsules

# For an MCP client, once a release includes the command (the `novafabric` console script)
uvx novafabric mcp serve --scope /abs/path/to/capsules
```

stdout carries JSON-RPC messages only: no banner and no Rich output. Warnings and errors go to
stderr. The command is a thin launcher: it hands its arguments unchanged to the server, which
validates them, and it imports the server only when it runs, so `nova --help` does not load it.
`python -m novafabric.mcp.evidence_server --scope DIR` starts the same server and keeps working.

Exit codes: `0` (the client closed stdin), `2` (`--scope` missing or not a usable directory, a
`--call-timeout` that is not a number in range, or an unrecognized argument). Client setup: [Connecting an MCP client](integrations/mcp-client-setup.md).

---

## Phase 3 — Distributed run commands (v0.15.0, ADR-0044/0045/0046)

Commands for parent/child capsule hierarchies (distributed Slurm/K8s runs).

### nova run new-run-id

Print a fresh ULID for use as `NOVAFABRIC_GLOBAL_RUN_ID`. Also available as top-level `nova new-run-id`.

```bash
export NOVAFABRIC_GLOBAL_RUN_ID=$(nova run new-run-id)
nova run new-run-id   # prints e.g. 01HXAY7MZPQRSTUVWXYZ
```

### nova run validate-distributed \<capsule-dir\>

Validate a distributed (parent/child) run from the parent's `capsule.json`: its `status`
and its child counts (`children_expected`, `children_arrived`). A parent marked `COMPLETE`
whose counts disagree (fewer children arrived than expected, or none at all when
`children_expected` is unset) is reported as `FAILED` with exit `1`, never `COMPLETE`. The
child capsules themselves are not opened.

```bash
nova run validate-distributed ~/.novafabric/capsules/01HXPARENT/
nova run validate-distributed ~/.novafabric/capsules/01HXPARENT/ --parent-run-id 01HXPARENT
```

Options:
- `--parent-run-id TEXT` — override parent run_id (default: read from `capsule.json`)

Exit codes: `0` = COMPLETE, `1` = FAILED, `2` = PARTIALLY_COMPLETE, `3` = RUNNING (children still arriving; releases up to v0.107.0 reported it as `FAILED` with exit `1`).

### nova run show \<capsule-dir\>

Show a parent capsule and optionally its children in a tree view.

```bash
nova run show ~/.novafabric/capsules/01HXPARENT/
nova run show ~/.novafabric/capsules/01HXPARENT/ --with-children
nova run show .novafabric/spool/ --run-id 01HXPARENT --with-children --output json
```

Options:
- `--run-id TEXT` — parent run_id (inferred from `capsule.json` if omitted)
- `--with-children` — render the full child tree. With or without it, and in both output
  formats, the status of a sealed run comes from its signed manifest, not from `capsule.json`
  (`unknown` when that manifest cannot be read). Reading the status does not check the
  signature; run `nova verify <capsule_dir>` for that.
- `--output text|json` — output format (default: `text`)

A capsule's parent and role are read from its `capsule.json`. A sealed capsule whose seal does
not name that file with its current bytes (edited since sealing, added after it, or a seal that
does not verify) is shown with `(unverified)`, and its `membership_verified` is `false` in
`--output json`. It is `true` when a valid seal covers the file, and `null` for a capsule that
is not sealed: there is nothing to check, so the file is read as before and nothing is claimed
about it. When other capsules shown beside it are sealed, an unsealed one is marked `(unsealed)`
in the text views (a tree with nothing sealed has no marks). The check verifies one seal per
capsule shown, so a tree of sealed capsules takes longer to print than before.

### nova run lineage \<run-id\>

Query lineage edges for a distributed run.

```bash
nova run lineage 01HXPARENT
nova run lineage 01HXPARENT --edge-types contains,spawned --output json
nova run lineage 01HXPARENT --spool-dir .novafabric/spool/
```

Options:
- `--spool-dir PATH` — capsule spool directory (default: `.`)
- `--edge-types TEXT` — comma-separated filter: `contains,spawned,delegated_to,replayed_from,member_of_session,wrote_memory,read_memory`
- `--output, -o text|json` — output format (default: `text`)

---

## Memory commands

Memory provenance (ADR-0143 P1). Answers the poisoned-read question: an agent
gave a bad answer from something it remembered — where did that value come
from, and who else read it?

These commands read `memory_operations.jsonl` from a capsule. A capsule
without that file is valid; the commands report no operations rather than
failing. **No memory values are shown** — provenance is by key only, so the
graph never becomes a second copy of the content (ADR-0021 §4).

### nova memory lineage \<capsule\>

List the memory provenance edges implied by a capsule: `wrote_memory`
(run → item) on each write or update, `read_memory` (item → run) on each
read. Deletes emit no edge.

```bash
nova memory lineage ~/.novafabric/capsules/01HXAY7M5JZ8R7K4P9DPBYK2WX/
nova memory lineage ~/.novafabric/capsules/01HXAY7M5JZ8R7K4P9DPBYK2WX/ --output json
```

Options:
- `--output, -o text|json` — output format (default: `text`)

### nova memory trace \<capsule\> --key \<memory-key\>

Back-trace one memory key: which runs wrote it (oldest first), and which
runs read it (the blast radius).

```bash
nova memory trace ~/.novafabric/capsules/01HXAY7M5JZ8R7K4P9DPBYK2WX/ --key user_prefs
nova memory trace ~/.novafabric/capsules/01HXAY7M5JZ8R7K4P9DPBYK2WX/ -k user_prefs -o json
```

```bash
nova memory trace runs/A/ --key user_prefs --also-capsule runs/B/ --also-capsule runs/C/
```

Options:
- `--key, -k TEXT` — memory key to trace (required)
- `--also-capsule PATH` — another capsule to search (repeatable)
- `--output, -o text|json` — output format (default: `text`)

**Scope, honestly:** a persistent memory store exists so one run can read what
another wrote, so a single capsule usually *cannot* answer this — the runs that
read a poisoned key live in their own capsules, not the writer's. Pass every
capsule that might have touched the key.

The result always reports **how many capsules were searched** and how many
carried memory operations, in both output formats. That matters: a blast radius
over 3 of 50 capsules is not the blast radius, and an answer whose coverage is
unstated reads as a complete one. Writers and readers are ordered by event time
*across* capsules, and a run appearing in two of them is counted once.

A capsule path that does not exist is an error, not a skip — silently dropping
one would shrink a blast radius without saying so.

A read may carry `origin_run_id` — what the reading agent believed it was
reading. That is recorded as a *claim* on the edge, not as the edge's source:
the answer to "who really wrote this" comes from the `wrote_memory` edges, not
from the reader's own assertion.

### nova memstore access ledger | derive | provenance (experimental, ADR-0171)

**Experimental** (ADR-0171 P2, NF-392 / NF-395 / NF-396). Governance evidence about a
long-lived, **shared, at-rest** store across runs — distinct from `nova memory`, which is the
per-run view. Reads `facets.memstore_mutation` (its `records_in_this_run`, and the `access`
block) from an **explicit list of capsules**; there is no cross-run index. Read-only: nothing
is written. Every output ends with the in-mission-boundary line: NovaFabric records evidence
about the store; it never hosts, serves, manages, or gates it.

```bash
# NF-392: who read/wrote which entry, and was it in the agent's declared scope?
nova memstore access ledger --capsule runs/A --capsule runs/B --store org-kb/support [--agent triage-agent] [--uncontained] [--json]
# NF-395: back-trace a read in run C to the store-write that seeded it, then upstream
nova memstore derive --entry bl-7 --run run_C --capsule runs/A --capsule runs/B --capsule runs/C --store org-kb/support [--namespace billing] [--ledger ledger.json] [--max-depth 8] [--max-nodes 500] [--json]
# NF-396: source → store-write → later runs for one entry
nova memstore provenance --entry pb-4471 --capsule runs/A --capsule runs/B --capsule runs/C --store org-kb/support [--namespace playbooks] [--ledger ledger.json] [--json]
```

- **`contained: false` is evidence, never enforcement.** It is computed from `allowed_scope`
  (`*`, `<namespace>`, or `<namespace>/<entry-glob>`, comma-separated; the namespace part is
  never a glob) and re-verified here, so a forged flag makes the command exit 1.
- **Binding is by content identity:** a read binds to the most recent recorded write of the
  same entry whose post-op `value_digest` equals the digest the read observed (a write provably
  after the read is excluded). A contradicting reader claim is `claim_mismatch`; a read of a
  value no supplied capsule recorded writing is `unresolved` — never invented.
- A `memstore_mutation` facet that is present but is not a mapping (a string, list or number)
  is malformed evidence, not an absent facet: it is reported as a finding and the command exits
  `1` (or `2` if nothing is left to trace). A facet that is missing or `null` is still absent.
- **Upstream hops** (`derive`) follow the origin run's reads made before its write:
  run-level co-occurrence, not proven causation. Cycle-safe and bounded (`--max-depth` 0–64,
  `--max-nodes` 1–10000); hitting a cap reports `truncated`.
- A capsule set that omits a run yields a partial mutation chain, reported as
  `ledger_chain_ok: false` (a warning; not repaired). `--ledger` takes the sealed sidecar
  (JSON list or `{"ledger": [...]}`) instead of re-assembling.
- Extra (undeclared) fields of an access row or block are checked with bounded work: mappings
  and lists nest at most 4 deep and one record's extras walk visits at most 8192 values;
  past either bound the block is malformed (exit 1).
- **Exit codes:** `0` reported (out-of-scope rows do not fail); `1` defective evidence (broken
  access chain, forged `contained`, malformed block, broken `--ledger` chain, a mutation record
  or access row carrying entry content in an undeclared field) or, for `derive`,
  a root read that binds to no recorded write; `2` nothing could be checked (unreadable/oversize
  capsule or ledger, no read/write of the entry to trace).
- Each capsule's manifest is read like every other capsule reader: a sealed capsule's from its
  seal (`.seal/manifest.dsse`), otherwise `capsule.yaml` or `capsule.json`, never through a link.

The other ADR-0171 surfaces (`nova memstore mutation show|verify`, `retention verify`,
`poisoning list`, `stale`, `conflicts`, `purpose`, `snapshot log`, `nova lineage memstore`) are
**planned**, not shipped.

### nova model chain show | verify (experimental, ADR-0152)

**Experimental** (ADR-0152 P2, NF-202 / NF-206). Reads `facets.model_provenance` from a
capsule's `capsule.yaml` and walks its `checkpoint_chain`, the declared ancestry of the
model the run used (base → sft → rlhf …). Read-only: nothing is written to the capsule.
Every output ends with the in-mission-boundary line: NovaFabric records and verifies a
model's declared training provenance by reference and digest; it does not train, tune or
serve models, and does not certify that any training was safe, lawful or unpoisoned.

```bash
nova model chain show   --capsule runs/01HX.../ [--json]   # hops in stored order, with parents
nova model chain verify --capsule runs/01HX.../ [--json]   # walk + recorded-head check
```

Options: `--capsule` (required) — capsule directory, or a bare run id under the capsule
store; `--json` — emit the report as JSON.

`verify` names each finding:
- `broken_parent` (with the hop), `cycle` (with the cycle), `duplicate_checkpoint`,
  `chain_too_large` — the ancestry cannot be resolved
- `parent_not_earlier` — a hop is stored before one of its parents
- `head_mismatch` — the recorded `checkpoint_chain_head` is not the head of the chain:
  hops were dropped, added, reordered or edited after it was recorded. This is the only
  check that catches a chain with its last hops removed
- `fingerprint_mismatch` — a recorded replay comparison bound a model other than the pinned
  one (`unpinned` is not a mismatch)
- `recorded_flag_contradicted` — the facet's own `verified` block claims a check passed that
  the walk fails

Statuses: `intact` (walk passes and the recorded head matches), `unbound` (walk passes but
no head is recorded, so a truncated chain would look complete), `broken` (any finding),
`absent` (no facet or no chain).

**Exit codes (`verify`):** `0` intact; `3` unbound or absent; `4` at least one finding; `2`
the capsule or `capsule.yaml` cannot be read (missing, linked, over 64 MiB, not a YAML
mapping) or the facet is malformed. `show` exits `0` whenever the facet can be read.

**Scope, honestly:** hop attestation signatures and producer references
(`model_signing_ref`, `slsa_provenance_ref`, data cards) are **not** checked; every report
lists them under `not_checked`. The other ADR-0152 surfaces are **planned**, not shipped:
the model group's provenance bind/show/verify, fingerprint pin, rlhf show, reconcile and
poisoning list verbs, and a model walk under the lineage group.

---

## Replay commands (v0.3)

### nova replay \<capsule\>

Replay a captured run. `<capsule>` is either the **run id** `nova capture` printed, or a
path to the capsule directory. A path that exists is always used as given; only a
reference that is not a usable path is looked up as a run id, in
`$NOVAFABRIC_CAPSULE_DIR` (default `~/.novafabric/capsules/`). Since v0.105.0
the lookup also covers the framework-adapter defaults — `$NOVAFABRIC_HOME/runs/` and
`./.novafabric/runs/` — announcing on stderr where the capsule was found, and failing
with every matching path listed if the id exists in more than one of them (see
§Framework Adapters, "Where adapter capsules land").

`mocked` and `intervention` check the capsule's seal before anything is served or run
(**experimental**): a seal that does not verify refuses the replay
(`CapsuleSealInvalid`, exit `1`), an unsealed capsule is replayed and reported as
`capsule seal: unsealed`, and the result holds `capsule_seal: {state, reason?}`. See
[the seal check](architecture/replay-modes.md#the-seal-check-experimental).

A capsule whose capture stopped part way (no `capsule.yaml`, or one that still carries
`metadata.capture_incomplete`) is still replayed, but `nova replay` first prints one
`warning: <capsule>: incomplete capsule: ...` line on stderr (**works today**; see
[If a capture stops part way](./architecture/run-capsule.md#if-a-capture-stops-part-way)).
The same applies to a capsule one of whose JSONL streams ends in a partial record (an
append cut short): the warning names the stream, and that record is not replayed.

```bash
# By run id — what `nova capture` hands you
nova replay 01HXAY7M5JZ8R7K4P9DPBYK2WX --mode forensic

# By path (a ./.novafabric/runs/<run-id>/ written by the in-process SDK works too)
nova replay ~/.novafabric/capsules/01HXAY7M5JZ8R7K4P9DPBYK2WX/ --mode forensic
nova replay ~/.novafabric/capsules/01HXAY7M5JZ8R7K4P9DPBYK2WX/ --mode mocked
nova replay ~/.novafabric/capsules/01HXAY7M5JZ8R7K4P9DPBYK2WX/ --mode semantic
nova replay ~/.novafabric/capsules/01HXAY7M5JZ8R7K4P9DPBYK2WX/ --mode exact
nova replay ~/.novafabric/capsules/01HXAY7M5JZ8R7K4P9DPBYK2WX/ --dry-run
nova replay ~/.novafabric/capsules/01HXAY7M5JZ8R7K4P9DPBYK2WX/ --output-dir /mnt/replays
```

Options:
- `--mode {mocked,forensic,semantic,exact,intervention}` — a **replay mode** (`mocked`, `intervention`: re-runs the workload) or a **capsule check** (`forensic`, `exact`, `semantic`: reads the capsule, executes nothing). Default: `mocked`. Tab-completion available via `nova --install-completion`.
  `exact` re-executes nothing: it checks whether the recorded run meets the exact-replay preconditions and exits `0` with `eligible for exact replay` when it does. An ineligible capsule (`env.lock` not `deterministic`, an unseeded model call, a non-re-runnable command, schema drift) exits `1` with `status: failure` in `replay_result.yaml` and each reason printed; it was a green tick and exit `0`. `semantic` prints the mean pairwise similarity of the recorded responses; with fewer than two responses there is nothing to compare, so `similarity_score` is absent (it read `1.0`) and `divergence_reason` says why.
- `--dry-run` — report what would execute without running; writes dry-run report and exits 0 — or exits 1, with the same `REFUSED: …` message and `error.type: CapsuleNotReplayable`, when the selected mode is `mocked` and the capsule records no command to re-run (see below) or records a model call mocked replay cannot serve (`error.type: ModelSurfaceNotServable`; each listed as `[LIVE] model call (<system>, <host>)`, or as `[intercepted, not served (no network)] model call (<system>, <host>)` when replay is sure to answer it without the network, see below), or records an observed LangChain tool call (not passed through `wrap_tools`) mocked replay cannot serve (`error.type: ToolSurfaceNotServed`; each listed as `[NOT SERVED] LangChain tool call (<name>)` with its reason), or exits 3 with `ToolOverrideUnenforceable` when a strict mocked replay would refuse to start (see *Per-tool overrides* below). In `mocked` mode each recorded tool call is labelled with exactly what the replay will do (`[MOCK]`, `[MOCK (never live)]`, `[MOCK (override not honoured: needs --allow-…)]`, `[LIVE]`, `[LIVE (override honoured)]`, `[DENY]`, `[COVERED by <tool>]` for a call recorded inside a tool call the replay is certain to serve, ADR-0306 r3c), followed by a `Tool overrides (replay.yaml)` table
- `--allow-readonly` — safety-ladder rung: permit `read-only` tools
- `--allow-mutating` — rung for `idempotent-write` and `non-idempotent-write` tools
- `--allow-external-side-effects` — rung for `external-side-effect` tools (implies `--allow-mutating`)
- `--allow-unknown-mutation` — rung for tools with `unknown` mutation class (implies every lower rung). **Every MCP call counts as `unknown`**, whatever class the capsule recorded, so this is the rung MCP calls need
- **Policy gate.** Any of the three write-permitting rungs (`--allow-mutating`, `--allow-external-side-effects`, `--allow-unknown-mutation`), alone or combined, triggers the audited `replay_mutating` policy check before the replay starts, in every mode and with `--dry-run`. A deny, or a policy-engine error, refuses the replay before anything runs. `--allow-readonly` and no flag are not gated. *Since v0.106.0:* up to v0.105.0 only `--allow-mutating` triggered the check.
- The four rungs drive the `--dry-run` report. In a `mocked` replay they gate the intercepted tool surfaces (MCP `call_tool`, `record.tool`, Google ADK tools through the tool plugin, and OpenAI Agents function tools and LangChain tools through their `wrap_tools`) in two places only — ADR-0306, experimental: under `--permissive` an unmatched call runs live only if its class is permitted (`none` always is; a `record.tool` call uses its declared class, an ADK tool the class `make_tool_plugin` declares, an Agents SDK or LangChain tool the class its `wrap_tools` declares, a LangChain or Agents SDK tool not passed through `wrap_tools` `unknown`), and a `replay.yaml` `allow: true` override re-executes a tool only if its class is permitted. They never stop a tool replay does not intercept.
- `--permissive` — `mocked` and `intervention` (ADR-0300): do **not** fail on divergence, and **send** a model call that has no recorded answer instead of refusing it (each one is printed and counted). On a served SDK surface whose recordings are exhausted it gets an empty reply with a warning (the pre-ADR-0300 behaviour), unsupported model surfaces run **live**, an unmatched MCP, `record.tool`, ADK, Agents SDK or LangChain tool call runs live only if a ladder flag permits its mutation class — `--allow-unknown-mutation` for MCP, the declared class for `record.tool`, ADK, Agents SDK and LangChain tools — and never when `replay.yaml` says `allow: false` (otherwise it is refused and counted in `replay_contract.tool_calls_refused`), and unconsumed recordings are only reported. *Changed in v0.105.0 (ADR-0306 Q3):* `--permissive` alone used to run every unmatched MCP call live. Every divergence is still recorded in `replay_result.yaml` (`divergence_reason`, `replay_contract.divergences`) and `--permissive` is listed in `policy_flags_used`. Exit 1 with any other mode than `mocked` and `intervention`; in `intervention`, which gates no tool, it only lets model calls be sent.
- `--refuse-undeclared` — `mocked` mode only, **experimental**, opt-in: a recorded model reply that asks for a function the capsule holds no result for is refused before the reply is served, so that function never runs. The replay ends `status: aborted` with `error.type: UndeclaredToolRefused` (exit `2`), naming the call. It covers the OpenAI Chat Completions, OpenAI Responses and Anthropic Messages SDKs. Default off: such a function runs live, as before. It permits no tool and is listed in `policy_flags_used`. Exit 1 with any other mode. See [undeclared functions](architecture/replay-modes.md#undeclared-functions-experimental).
- `--allow-request-changes` — `mocked` mode only, **experimental**: a replayed model request whose model or messages differ from the recorded one is only reported (advisory `model_request_content` check and a `warning:` line). Without it such a request is the divergence `model_request_mismatch`: the recorded response is served, and the replay ends `status: failure` (exit `1`, verdict `diverged`). Messages that differ only in text written like a date or a time of day are noted (`request changed: time values only`), not failed — a heuristic. Use it when you changed a prompt or model on purpose. It permits no tool and is listed in `policy_flags_used`. Exit 1 with any other mode. See [changed model requests](architecture/replay-modes.md#changed-model-requests-experimental).
- `--require-faithful` — `mocked` mode only, **experimental** (ADR-0321): exit `4` unless the replay's `fidelity.verdict` is `faithful` and `replay_contract.network_observation_coverage` is not `partial` (the verdict means: it replays the recorded exit code, stdout — RFC 4122 UUIDs masked —, every file effect of the recorded run and the call sequence, with no divergence and no live call that replay can observe, in a launched Python process replay observed, with something beyond the exit code compared — see [what `faithful` covers](architecture/replay-modes.md#what-faithful-covers-the-supported-scope); raw stdout and stderr bytes are advisory; anything required that was not compared, such as a file a served tool wrote or a capsule with no file-effects record, is `not_compared`), and exit `0` when it is — also for a faithful replay of a run that failed at capture. A `partial` coverage (a child that could not report in, or a loaded native transport such as `grpc` or `uvloop`) exits `4` even under a `faithful` verdict, with the reason printed, because the live-call count is then a lower bound; this gate is opt-in and the verdict value is unchanged. It replaces the replay's own exit code; a replay refused before it ran keeps its refusal code. Exit 1 with any other mode.
- `--hermetic` — `mocked` mode only, **experimental**, Linux (ADR-0322, new in v0.109.0): run the replayed process tree in a sandbox with no network beyond its own loopback (host loopback services included), a read-only host filesystem, and only a private copy of the working directory and a temporary directory of the replay writable (the directory you run from is **not written**; the workload's outputs are discarded with the copy, and a directory over 100,000 entries or 2 GiB is refused with `check: workspace`); served model/tool calls still work. Reads are not limited: the command can read any file your user can, outside the masked directories. Nor is the environment: the command gets all of your variables, API keys included, except `SSH_AUTH_SOCK`, `DBUS_SESSION_BUS_ADDRESS` and `DOCKER_HOST` (a server replay is limited to what its program needs; see the [server administration guide](ops/server-admin-guide.md)). The file-effects check reads only that copy: a recorded file anywhere else, or behind a symbolic link, is not compared. Under bubblewrap, `strace` (when installed and able to trace the sandbox) counts from outside it the IPv4/IPv6 `connect()` calls that failed with `ENETUNREACH`, `EHOSTUNREACH`, `EACCES` or `EPERM` (`counting: strace`, `connections_blocked`, ADR-0367); `EINPROGRESS`, `ECONNREFUSED` and a blocked UDP `sendto` with no `connect()` are not counted. Otherwise, and under Landlock, `counting` is `none` and the count is `null`, never 0. Two backends, chosen by preflight: bubblewrap (`bwrap`: a private network namespace; `/run`, `/tmp`, `/var/tmp` and `$XDG_RUNTIME_DIR` masked) and, where unprivileged user namespaces are restricted (stock Ubuntu 24.04), Landlock + seccomp (Linux >= 6.7, Landlock ABI >= 4: every TCP connect/bind denied, loopback included; UDP, raw, MPTCP and Unix socket creation denied; host `/tmp` and `/run` stay readable; `TMPDIR` points into the replay's temp dir; permissions, ownership, timestamps and extended attributes of the user's files **can still be changed**). The result carries a `hermetic` block naming the `mechanism` and what it does (`enforced`) and does not (`not_enforced`) enforce, and the summary a `hermetic:` line. If no backend can be set up (not Linux, no `bwrap` or its namespaces denied and no usable Landlock, or the working directory is `/`, a masked directory or under `/run`, or an adapter capsule records a working directory other than the one you run `nova replay` from) the replay is refused before anything runs: `error.type: HermeticUnavailable` with the failed `check` (`no-backend` lists every `attempts` entry), exit `5`, also under `--dry-run`. See [Hermetic replay](architecture/replay-modes.md#hermetic-replay---hermetic-experimental-adr-0322). Exit 1 with any other mode.
- `--hermetic-backend auto|bwrap|landlock` — with `--hermetic` only, **experimental** (ADR-0322 amendment, new in v0.109.0): `auto` (default) tries bwrap, then Landlock + seccomp; `bwrap` or `landlock` is the only backend tried, refused with exit `5` if unavailable. A named backend appears in `policy_flags_used` as `--hermetic-backend=<name>`. Exit 1 without `--hermetic`.
- `--output-dir, -o PATH` — base directory for replay output (default: `$NOVAFABRIC_HOME/replays/`, the directory `nova init` creates; up to v0.106.0 it was `./.novafabric/replays/` under the current directory)
- `--environment ENV` — experimental (ADR-0126): only replay a capsule that recorded `ENV` as its `deployment_environment` (exact match, case-sensitive). Otherwise exit 2 before anything runs; a capsule with no recorded environment is refused. Usable as a CI gate, e.g. `nova replay --environment staging --dry-run <run-id>`. The `replay_mutating` policy input also carries the recorded value as `input.resource.deployment_environment` (`null` when absent).
- **Project maskers** (experimental, ADR-0135) — `mocked` and `intervention` replays mask the replay capsule and `replay_result.yaml` with `.novafabric/masking.yaml` from the directory you run `nova replay` in. A config or masker that cannot be loaded refuses the replay before anything runs: `status: aborted`, `error.type: MaskingPipelineError`, exit `2`. A config or module inside the capsule, or a capsule on the import path, is refused the same way (for example `nova replay .` from inside a received capsule that has its own `.novafabric/`). If the replay capsule cannot be masked it is removed and the replay ends `status: failure` with the same `error.type` and exit `2`. An output stream a masker changed is not compared (verdict `not_compared`). Maskers rewrite messages, notes, names and paths in `replay_result.yaml`, never the verdict, check names or other values NovaFabric defines; those masks are not listed in `redaction-proof.json`, which is written first. Ctrl-C while the capsule is being written removes what no masker has read; a replay killed outright then leaves the raw output streams in the replay directory, and the `stdout_sha256` / `stderr_sha256` checks are digests of the raw streams.
- `--intervention-file PATH` — InterventionSpec YAML for `--mode intervention` (experimental, ADR-0086): one target selector (`event_index` or `span_id`) + exactly one substitution (`replace_model_response` / `replace_tool_result` / `mutate_payload`) + optional named check-functions (`fatal: true` aborts). The output capsule is diffable against the baseline with `nova diff`. It is secret-scanned like a captured one and keeps no more of the substitution than capture would: inline media becomes references (the bytes only with `NOVAFABRIC_CAPTURE_MEDIA=1`), and below the `forensic` / `air_gapped` capture level a tool record that was captured as digests only stays digest-only. Checks are decided on the values as written. Only a `model-calls` substitution reaches the re-executed workload; a `tool-calls` one changes the output capsule and the checks only (tools run live), which the result records as `intervention.substitution_delivered_to_workload: false` and the CLI reports as a warning. `replace_model_response` is the response text (`"DENY"`), a message (`{content: …, tool_calls: …, finish_reason: …}`) or a list of choices; it replaces the record's `gen_ai.response.choices`, which is what replay serves (any other shape is refused). A check's `field` is a dotted path into the record, where a number indexes a list: `gen_ai.response.choices.0.message.content`. Releases up to v0.107.0 wrote the value to a `response` field replay never read, so the re-run was served the recorded answer although the result said the substitution was delivered. The spec is read as text in the locale encoding (UTF-8 on a standard setup); a file that does not decode (a UTF-16 save, a binary file) is refused as an intervention error with exit 1.

**Environment warnings.** Every mode compares the capsule's `env.lock` (Python version and interpreter, host OS) with this host and lists each difference in the result's `env_warnings` (`field`, `recorded`, `current`, `severity`, `message`); they warn and never refuse. A field that is absent or null is not compared. A field that is present but malformed (a section that is not a mapping, or a value that is not a string, such as an unquoted `version: 3.12`, which YAML reads as a number) is a `major` warning naming the field and its type, never a match. Until this release such a field crashed `nova replay` with a traceback.

**A `replay.yaml` override whose `allow` is not a boolean is refused.** `allow: "false"`, `allow: 0` or `allow: "no"` (quoted) used to be skipped silently, which dropped the deny its author meant. `--mode mocked`, the only mode that enforces overrides, now stops before anything runs with one `error: replay.yaml is present but cannot be used: tool_overrides[N] (tool '…'): allow is not a boolean …` line and exit `2`, and nothing from the file is loaded. The other modes run no tool dispatcher, so a capsule check of a stored capsule stays readable: they load no override and `--dry-run` names why (`replay.yaml tool_overrides not loaded: …`). The message names the entry and its tool, never the value. `allow: null` still counts as unset. The same refusal (`… action is neither replay nor refuse …`) applies to a legacy `action` other than `replay` or `refuse`, such as `action: mock`, when no boolean `allow` is set, to a `tool_overrides` that is not a list, and to an entry that states a decision but has no `tool_name` string. An entry with neither `allow` nor `action` states no decision and denies nothing, so it is still ignored. A tool named twice keeps its deny: a later `allow: true` never lifts an earlier `allow: false`.

**Environment warnings.** Every mode compares the capsule's `env.lock` (Python version and interpreter, host OS) with this host and lists each difference in the result's `env_warnings` (`field`, `recorded`, `current`, `severity`, `message`); they warn and never refuse. A field that is absent or null is not compared. A field that is present but malformed (a section that is not a mapping, or a value that is not a string, such as an unquoted `version: 3.12`, which YAML reads as a number) is a `major` warning naming the field and its type, never a match. Until this release such a field crashed `nova replay` with a traceback.

**Mode contracts.** Replay modes: `mocked`, `intervention`. Capsule checks: `forensic`, `exact`, `semantic`.

| Mode | Re-executes command? | Re-executes models? | Re-executes tools? | Output |
|---|---|---|---|---|
| `forensic` | No | No | No | Inspection report |
| `mocked` | Yes (Python workloads) | From the capsule: OpenAI `chat.completions` and Responses API, Anthropic `messages` — sync or async, streamed or not. Experimental: Ollama `/api/chat` and `/api/generate`; AWS Bedrock `Converse` / `ConverseStream`; a call sent through `httpx` or `requests` to a model host in the URL registry, from its recorded response bytes (for example Hugging Face Inference, Google Gemini, Google Vertex AI, Mistral, raw HTTP to OpenAI or Anthropic, and OpenAI-compatible local servers added with a registry override). Experimental: the Anthropic `messages.stream()` helper, from a capsule that recorded its calls (an older capsule: refused). `parse`, legacy completions, `with_raw_response`: refused (live with `--permissive`). A capsule recording a model call none of these serves (its response was not recorded): refused before spawning (`ModelSurfaceNotServable`; live and reported with `--permissive`) | MCP `ClientSession.call_tool`: from the capsule, unmatched calls refused (live with `--permissive` only with `--allow-unknown-mutation`). Functions declared with `novafabric.capture.record.tool` (experimental, ADR-0306): from the capsule before the body runs, unmatched or unservable calls refused (live with `--permissive` only if an `--allow-*` flag permits the declared mutation class). Every other tool: **live** | Replay result with served/unmatched counters and any divergence |
| `semantic` | No | No | No | Similarity score (0–1.0) across model call responses |
| `exact` | No | No | No | Eligibility check: deterministic env + seeded calls |
| `intervention` | Yes | Substituted + recorded; an unanswered model call is refused (sent with `--permissive`) | **Live** (no tool dispatcher) | Counterfactual capsule marked `replay_mode: intervention` (experimental, ADR-0086) |

`mocked` is **fail-closed** (ADR-0300): an extra model call, a provider or order
mismatch, an unsupported model surface, an unmatched MCP or `record.tool` call, a
`record.tool` record that cannot be served, or a recorded
response that is never requested makes the replay `failure` (exit 1) with a
`divergence_reason` — even if the workload caught the error and exited 0. See the
[support matrix](architecture/replay-modes.md#support-matrix).

**Capsules with no command to re-run.** A capsule written by a framework adapter or
the `@agent` decorator (`novafabric.sdk.agent`; `capture_mode: sdk-decorator`, `command` is a label
such as `@langgraph:demo`), one imported from OpenTelemetry spans (`otel-import`), or
one with an empty `command` cannot be re-run — except an adapter capsule that records
its process invocation and passes every guard (experimental, ADR-0306 Q7; the refusal
then names the failed guard in `error.guard`, see *Replaying an adapter capsule* under
Framework Adapters). `mocked` refuses it before anything is
spawned: `status: aborted`, `error.type: CapsuleNotReplayable`, exit 1 (also under
`--dry-run`). `intervention` emits the counterfactual streams without re-running and
records `intervention.downstream_reexecuted: false`. `exact` reports it not eligible.
`forensic` and `semantic` work as for any capsule. See
[which capsules each mode accepts](architecture/replay-modes.md#which-capsules-each-mode-accepts).

**Model calls replay cannot serve** (works today, new in v0.109.0; ADR-0319). `nova replay --help`
lists the model calls `mocked` serves; the list is generated from the replay engine's table
of served surfaces, so it cannot drift from the code. A capsule that records a model call
none of them serves — one whose response was not recorded, for example
`NOVAFABRIC_CAPTURE_WIRE_RESPONSES=off`, a capsule recorded before the surface was served, a
binary or non-UTF-8 body, a body over the size cap, or a client the wire layer does not read,
such as `urllib3` directly, or `aiohttp` captured below `NOVA_CAPTURE_LEVEL=forensic` — is refused before anything is
spawned: `status: aborted`, `error.type: ModelSurfaceNotServable` (count and endpoint
host per `gen_ai.system`), exit 1, also under `--dry-run`. The dry run lists such a call as
`[intercepted, not served (no network)]` when replay is sure to answer it without the network
(only for a call the OpenAI or Anthropic SDK hooks recorded with a response id), and as `[LIVE]`
otherwise, including whenever the capsule leaves it in doubt. When the capsule does not store a call's content (a record minimized by a content
policy; an internal, experimental format), the refusal also says that the content was
withheld and that nothing ran live. `--permissive` runs the replay anyway and
reports `model_calls_not_servable` and
`replay_contract.model_calls_not_servable_by_system`; the call is **not served from the
capsule**. What happens next depends on the surface: a call on an SDK method replay
intercepts (OpenAI Chat Completions, Anthropic Messages) whose reply was not recorded gets no
recorded response and never reaches the network (`model_queue_exhausted`; the workload sees
no reply and the verdict is not faithful), while a call replay does not intercept (an Ollama
`/api/embed`, say) reaches its server unless `--hermetic` blocks it. For withheld content, the
`model_surface_not_servable` divergence also says so.
Only calls that went to the network are counted in
`replay_contract.model_calls_live`, and the `model_surface_not_servable` divergence and the
summary line state that count: `model calls: 0 of 1 recorded served from the capsule, 0
unmatched; 1 NOT servable (ollama: 1 (127.0.0.1:11434)) — not served from the capsule; 1
model call counted live`. Up to v0.108.0 such a call was ignored and the replay reported
`0 of 0 served` and success; up to v0.114.0 the divergence and the summary line said it
"ran live", which was wrong for an intercepted call.

**LangChain tools and OpenAI Agents function tools not passed through `wrap_tools`**
(experimental, new in v0.109.0; ADR-0306 r3 amendment; the Agents SDK observer is checked against
`openai-agents` 0.24.0 only). `nova capture` records them (see
[the LangChain tool seam](#langchain--langgraph-tool-seam--record-and-serve-tool-calls-experimental)),
and mocked replay **serves their recorded results by default**, like a `wrap_tools` tool
declared `unknown`: the body never runs. That needs the result in the capsule, which
capture keeps only at `NOVA_CAPTURE_LEVEL=forensic` (or `air_gapped`). A capsule whose
observed records cannot be served — captured at the default level, a recorded failure,
a non-JSON result — is refused before anything is spawned (`status: aborted`,
`error.type: ToolSurfaceNotServed`, count, tool names and reasons per surface in
`error.tool_calls_not_served_by_surface`; the message says to capture again), exit 1,
also under `--dry-run` (each listed as `[NOT SERVED] LangChain tool call (<name>)` or `[NOT SERVED] OpenAI Agents tool call (<name>)`). A
call with no matching record — for instance in a capsule that recorded no tool calls —
is refused before its body runs. A record captured without its result is still served when
the next recorded model request echoes that result under exactly the recorded
`result_digest` (counted in `replay_contract.tool_calls_mocked_by_source.model-request-echo`;
the CLI prints `N of the served tool results came from the next recorded model request`).
An echo whose text is JSON nested deeper than the interpreter can parse is read as text only;
it never stops the replay.
The result of a run's **last** tool call — or of any call whose result ends the run — never
went back to a model, so no recorded request holds it and nothing else in the capsule is a
digest-checked source (below `forensic` the final graph state is kept only as a digest, and
`outputs/stdout.txt` holds a result only if the workload printed it verbatim). It is never
guessed: the refusal reason, the `--dry-run` `[NOT SERVED]` line and the capsule's
`replayability.json` name it (`result never sent to a model: …`; `result_never_sent_to_a_model`
lists the tools, or is the `cause` of a `tool_result_not_servable` reason) and say what works —
capture at `NOVA_CAPTURE_LEVEL=forensic`, or replay `--permissive --allow-unknown-mutation`
(experimental, new in v0.109.0; ADR-0306 r3b). A request that carries the result in a form whose
digest does not match, and a capsule whose model calls hold no request messages, are named
too.
Under `--permissive` such calls run live only with `--allow-unknown-mutation`; each is counted in `tool_calls_live` and named in a
`[LIVE] tool call (…)` summary line. **Behaviour change:** up to v0.108.0, unwrapped LangChain
tools and unwrapped Agents SDK function tools were not recorded or counted at all and ran
live in every mocked replay.

**Calls inside a served tool call** (experimental, new in v0.109.0; ADR-0306 r3c). A model or
tool call recorded inside a tool call that the replay is certain to serve is never made:
the served call's body does not run. Such a record — an inner tool call that could not
be served, or an inner model call on a surface replay does not serve — no longer makes a
strict replay refuse up front (`ToolSurfaceNotServed`, `ModelSurfaceNotServable`), is
left out of `model_calls_not_servable`, and `--dry-run` lists it as `[COVERED by <tool>]`
(model calls as `[COVERED by <tool>] model call (<system>, <host>)`). The capsule's
`replayability.json` counts it under `covered` in `model_calls` / `tool_calls`. It applies
to `record.tool` boundaries, LangChain tools, ADK tools (an `AgentTool`) and Agents SDK
tools (`Agent.as_tool`). "Certain to be served" fails closed: the outer record must be
servable and count its nested records; the chain of `within_tool_call_id` links up to it
must be complete and unambiguous (each id held by exactly one record); and the outer
call must never run live in this replay — not under `allow: true` with a ladder flag
(re-execution), and not under `--permissive` when an unmatched call could run live (a
wrapped tool's mutation class is declared by the workload at replay, so any ladder flag
counts; an observed tool is always gated `unknown`). `allow: false` still serves a
matched call, so it still covers. When the outer call is not served, its inner calls are
made and accounted exactly as before (served, refused, or live and counted).

**Network scope and child processes** (works today, new in v0.109.0; ADR-0319). The live-connection
count covers every observed Python process of the replayed tree
(`network_observation_scope: python-process`): the replayed process and its Python
children, including those whose environment drops the replay's variables (an MCP stdio
server started by `mcp`'s `stdio_client`); `network_connections_live_children` is their
part. The count is of `connect`/`connect_ex` *attempts*, whatever their outcome;
Only `connect`/`connect_ex` on IPv4/IPv6 Python sockets is counted.
`replay_contract.network_connect_outcomes` lists, per destination, how each attempt ended
(`ok`, `in_progress`, `timeout`, `error`, `unknown`, or an errno name such as `ENETUNREACH`). Processes started (`ssh`, `curl`, `git`, …) are counted in
`replay_contract.child_processes_spawned` and named in `child_processes_argv0`; those that
did not report their own connections are counted in `child_processes_unobserved`, and
`network_observation_coverage: partial` marks the connection count as a lower bound —
`nova replay` says so in words. A process that loads `grpcio`, `uvloop` or a native HTTP client
(`curl_cffi`, `primp`, `pycurl`, `pyreqwest`, `rnet`, `smithy_http.aio.crt`) is named in
`replay_contract.network_observation_gaps` (experimental; the transport was *loaded*, not proven
used) and makes the coverage `partial` too (`--hermetic` still blocks such a transport at the kernel); `nova replay` prints the gap next to the fidelity
verdict. The verdict is not changed by it, so such a run can read `faithful`; `--require-faithful`
exits `4` on it, as on any `partial` coverage (experimental). Only the modules listed here are
recognised, so `complete` coverage is still no proof that every connection was seen. File activity is not observed. Neither is a connection that
native code opens itself, without Python's `socket` module (`grpcio`, `uvloop`'s own TCP
connect, other native extensions), nor are Unix sockets (named in `network_observation_gaps`; the coverage reads `partial`) and DNS lookups: none is counted or fails a strict replay, and the verdict can
still read `faithful`; a datagram sent with `sendto` / `sendmsg` and a direct `_socket` connect are counted (experimental); `--hermetic` (experimental, Linux) runs the replay without network
access. A command that is not Python is not observed itself; when no Python process reports
in, `network_observed` is `false` and `nova replay` prints `network: not observed`. A zero
count never shows that nothing reached the network. In a strict replay, any observed
connection past loopback (not 127.0.0.0/8, `::1` or `localhost`) by an observed process is
the divergence `unserved_network` and fails the replay (`✗ unserved network: …` line,
`replay_contract.network_connections_unserved` / `network_destinations_unserved`,
`unserved_network_policy: divergence`); `--permissive` counts it (`reported`). The child
counts are report-only, except that an unobserved child keeps the fidelity verdict from `faithful`. Up to v0.108.0 a child whose
environment was stripped was not observed and the replay reported `0` connections for it.

**Hugging Face Hub requests in a mocked replay** (experimental). A `huggingface_hub` client with an explicit
provider asks the Hub which provider serves the model (`GET /api/models/<id>`), a request no capsule has an
answer for. A strict replay refuses it before any connection is opened: the divergence `hub_lookup_unserved`
(new), replay status `failure`; `--permissive` lets it run live and reports it. A 2.x client's background
`GET /api/agent-harnesses` is not a divergence: it is answered locally with a `404`, never sent, and listed
in `replay_contract.side_requests_unserved` (informational, status unchanged). See
[Hugging Face](integrations/huggingface.md).

**A model call with no recorded answer is not sent** (experimental). A `mocked` replay (with or
without `--require-faithful`, `--refuse-undeclared` or `--allow-request-changes`) and an
`intervention` replay refuse it before it leaves the process: the workload gets an exception, the
divergence `unrecorded_model_call` (or `wire_request_mismatch`, `unsupported_surface`,
`model_queue_exhausted`) is recorded, and the replay fails. `--permissive` sends it, prints it
(`✗ sent live (--permissive): N model call(s)`), lists the divergence and counts it in
`replay_contract.model_calls_live`, so the run is never `faithful`. With `--hermetic` on the
Landlock backend nothing can be sent, so the call is reported as blocked
(`✗ blocked by --hermetic (--permissive): N model call(s)`) and counted in
`replay_contract.model_calls_blocked` instead. On the bubblewrap backend it is still reported as
sent live: a server inside the sandbox, or a Unix socket on a visible path, can answer it.
One exception: a served SDK
call with no recorded response left (`model_queue_exhausted`, `provider_mismatch`) is not sent
under `--permissive` either; it gets an empty reply with a warning and is not counted live. An
`intervention` without `--permissive` refuses that call too.

Besides the served model surfaces, this covers a `POST` that replay does not serve, sent through
`httpx`/`httpx2`, `aiohttp`, or `urllib3` (which carries `requests`), when:

- its path ends in `/chat/completions`, `/completions`, `/responses`, `/embeddings`, `/messages`,
  `:generateContent`, `:streamGenerateContent`, `/api/chat`, `/api/generate` or `/v2/chat`, or is
  a Bedrock runtime `/model/<modelId>/converse` or `invoke` route (streamed ones included), on
  **any** host, loopback and through `HTTP_PROXY` included; or
- it goes to a `host:port` the capsule recorded a model call to, or to a host the URL registry
  classifies as a provider the capsule recorded calls for, on any path except metadata and
  control-plane requests (Ollama `/api/tags`, `/api/show`, `/api/version`, `/api/ps`; the Bedrock
  control plane).

The path is read as a server would resolve it: percent-encoding, `.` / `..` segments and a `;`
parameter do not hide it. A body that is one bare JSON-RPC 2.0 message is not judged on
`/messages`, or on a recorded host's path that is not in the first list: MCP's SSE transport
posts to `/messages/`. A client's own transport is judged twice over: the request handed to it,
and whatever it really sends underneath (an in-process app, a rewritten URL).

The path alone decides the first rule, so a `POST` to such a path that runs no model (an
application's own `/messages`, `/api/chat`, `/api/generate` or `/v2/chat` endpoint, or a call
into an `httpx.MockTransport` or a `TestClient`) is refused too; `--permissive` sends it.

**What is not detected** — these still leave the process:

- a `POST` to any other path on a host the capsule recorded no call to (for example Ollama
  `/api/embed`, a Bedrock `/async-invoke`, Cohere `/v1/chat`);
- `GET` requests and WebSockets;
- clients other than those above: `urllib.request`, `http.client`, `urllib3`'s
  `HTTPConnection.request` without a pool, `pycurl`, `grpcio` and other native transports;
- programs that are not Python, and child processes started without the replay's environment or
  with `python -S` / `-I`;
- an `aiohttp` redirect (it is followed below the patched method);
- a URL that `aiohttp` client middleware rewrites (it runs below the patched method);
- `urllib3`, `requests` or another hooked library re-imported or reloaded after replay
  installed its hooks;
- an in-process stand-in that answers below the SDK method replay replaced: it reaches no
  transport at all.

**A library that arrives late** (`openai`, `anthropic`, `httpx`, `httpx2`, `urllib3`, `aiohttp`)
that could not be imported when the replay started has no hooks. If the workload imports it later,
for example after adding a directory to `sys.path`, the import is refused with the divergence
`unhooked_library` and the replay fails; `--permissive` allows it, says so, and does not count its
calls. A module of your own with one of these names counts as that library.

In a strict replay, one of these that reaches a destination past loopback is still seen as a
network connection and fails the run afterwards (`unserved_network`); to loopback it is only
counted. An `intervention` replay reports neither. `--hermetic` blocks at the kernel instead.

**An incomplete replay event log** (experimental). The replayed process writes what replay did to an
event log, and never lets a failed write reach the workload. Each line now carries its writer and a
sequence number, and each writer keeps a small ledger file beside the log, opened at its first event
and rewritten in place, after each line, with the numbers it tried to write. A number the log lacks
(the last one too, with the log never writable again), numbered lines with no ledger, or a ledger that
does not read (empty, torn) is the divergence `event_log_incomplete` under every policy, so the verdict
is not `faithful` (a strict replay fails). Before this, a lost line was silently missing, so a lost
live call read as none. An event log from before the numbering is judged as before. Limit: the ledger
follows the line, so a process killed between a failed line and its ledger update hides that line.

**Per-tool overrides** (experimental, since v0.105.0, ADR-0306). A capsule's `replay.yaml`
`tool_overrides` (`{tool_name, allow}`, or the legacy `action: replay|refuse`) are
enforced inside the replayed `mocked` process on both intercepted surfaces. A restriction
from the capsule holds and a permission needs the operator: `allow: false` is never run
live, even under `--permissive` (a recorded result is still served); `allow: true`
re-executes the tool only with the `--allow-*` flag for its class, otherwise the
recorded result is served and `override_not_honoured` is reported. An `allow: false`
on a tool recorded on a transport replay cannot intercept cannot be enforced: a strict
replay refuses to start (`status: aborted`, `error.type: ToolOverrideUnenforceable`,
exit 3, also under `--dry-run`); `--permissive` starts and reports an
`override_unenforceable` divergence. Each override's outcome is written to
`replay_contract.tool_overrides`.

**Fidelity verdict** (`mocked`, experimental, ADR-0321). `status` keeps its meaning — how
the replayed process ended. `fidelity.verdict` says whether the replay reproduced the
recorded run: `faithful` (exit code, stdout digest after the declared `volatile-ids/1`
rule set — RFC 4122 UUIDs masked, nothing else —, every file effect of the
recorded workload, model and tool call sequence all equal — the raw stdout and
stderr digests are compared but advisory, never in the verdict; no divergence; no live or
unintercepted call that replay can observe), `diverged` (the differing checks are named, and the files that
differ), `failed` (refused, timed out, not launched, dispatcher not installed) or
`not_compared` (a required comparison could not be made — never `faithful` by default). `faithful`
needs positive evidence (experimental): the capsule's command is a Python interpreter or a script
whose `#!` line names one, not started with `-I`, `-E` or `-S` (a shell, `env` or `uv run` wrapper is
not recognised); that process reported its observers installed (`observation` check); and recorded
stdout, the content of a file written again or a served call was compared (`outcome_evidence`
check; stderr does not count). A zero count of live calls is never enough by itself.
**A streamed call's content and tool-call argument strings are compared, piece by
piece** (experimental, `stream_bytes` check; OpenAI Chat Completions, Responses API and
Anthropic Messages): a difference makes the verdict `diverged`. A chunk or block that
replay does not serve as it arrived (Anthropic citation blocks, `thinking` blocks unless
the capture ran at `NOVA_CAPTURE_LEVEL=forensic`,
an extra delta field) makes it `not_compared`. Not checked: the values of other fields
of a chunk (ids, timestamps, usage counts). Ollama and Bedrock streams are compared as
bytes, apart from the random padding field of Bedrock events: one replay cannot rebuild is
`not_compared`. The check covers where a stream was cut and how it was laid out, not the
values in it.
A capsule captured by an earlier version did not record the pieces, so replaying a
streamed call from it reads `not_compared` (`--require-faithful` exits `4`); capture the
run again to compare it. A stream of more than 20000 fragments (one fragment is one
content or argument string in one chunk) also reads `not_compared`, and capturing it
again does not change that.
**An unchecked required comparison never passes:** every file the recorded run wrote, renamed or
removed must be compared (or the complete record must list none). The verdict is `not_compared`
when the capsule has no usable file-effects record (captured by an older release or an SDK adapter,
a non-Python workload, a container or batch runner), when a served tool had written a file (the tool
does not run, so the write is not repeated), when the replay did not repeat a recorded write, rename
or removal or left a recorded file unchanged, when the run wrote a file and then deleted it, or when
an observed Python process forked or started a program that does not report its file writes
(a shell, a compiled launcher such as `mpirun` or `srun`, `python -I`). The system's own
`uname` (plain flags, no operand, started with `subprocess.Popen` without a `preexec_fn`, no
`LD_*` variable in the environment, which on Linux is read as the C library holds it and elsewhere
needs an explicit `env`), which `platform.platform()` runs once per process, does not count. Forked children and
programs the replay cannot show to report in are current limitations, not planned work, so Linux
`multiprocessing` workers and `mpirun` or `srun` launches are likely to read `not_compared`. Files
a compiled library writes inside an observed Python process leave no record: they do not make the
verdict `not_compared`, and `faithful` does not cover them.
Nothing is excluded for its name or for being deleted; the four documented rules that do exclude a
path are listed in the result. The replay itself runs as before; only `--require-faithful` changes the exit code. See
[what `faithful` covers](architecture/replay-modes.md#what-faithful-covers-the-supported-scope).
A faithful replay of a run that failed is `status: failure`, `fidelity.verdict: faithful`.
Responses are served by position, so each served request is also compared with
the recorded one (model and messages, experimental): a changed one is the
divergence `model_request_mismatch`, which fails the replay (exit `1`, verdict
`diverged`), and one that cannot be compared gives `not_compared`.
`--allow-request-changes` reports changes without failing. See
[changed model requests](architecture/replay-modes.md#changed-model-requests-experimental)
for what is and is not compared. A timestamp the workload prints still
makes the replay `diverged`. The replay directory
also holds a replay capsule (`capsule.yaml` with `replay_mode: mocked` and
`replay_of_run_id`, the served call streams, `outputs/`), so
`nova diff --assert-no-regressions <capsule> <replay-dir>` compares the two runs. See
[Fidelity verdict](architecture/replay-modes.md#fidelity-verdict-adr-0321-experimental).

**Exit codes:** `0` — replay succeeded, or a `--dry-run` the real run would not refuse ·
`1` — replay failed or was aborted (a divergence under the fail-closed default,
`CapsuleSealInvalid`, `CapsuleNotReplayable`, `ModelSurfaceNotServable`, a replayed command that could not be launched —
`error.type: ReplayLaunchError` — a fatal intervention check) or a usage
error · `2` — `--environment` did not match the capsule's recorded environment, or
`capsule.yaml` is not a YAML mapping (nothing runs) · `3` —
`mocked` refused to start because a `replay.yaml` `allow: false` override cannot be
enforced (`ToolOverrideUnenforceable`, also under `--dry-run`) · `4` — `--require-faithful`
and the fidelity verdict is not `faithful` (experimental) · `5` — `--hermetic` and the
sandbox cannot be set up here (`HermeticUnavailable`, also under `--dry-run`; nothing ran;
experimental) · `124` —
`mocked`/`intervention`: the replayed command did not finish within 600 s and was killed
(`error.type: ReplayTimeout`, printed and recorded in the replay result) · any
other non-zero value — `mocked`/`intervention` pass through the replayed command's own
exit code. A command that itself exits `124` also yields `124`, but with no
`ReplayTimeout` error; `error.type` is what tells the two apart.

Output is written to `$NOVAFABRIC_HOME/replays/<replay-ulid>/replay_result.yaml`.

When the launched process was observed and no recorded model or tool call was served (a run that
recorded none, for example), a line `recorded calls: none were served, so no recorded model or tool
call was checked (coverage note, not a safety claim)` follows the fidelity line
(**experimental**, new in v0.117.0; the verdict and the exit code do not change). The same fact is
the optional `fidelity.recorded_call_substitution_exercised` key of `replay_result.yaml`.

```
✓ Replay written: /home/you/.novafabric/replays/01HXBM1Y3K2NGH9V0RD9P0ZDC4  (replay_id=01HXBM1Y3K2NGH9V0RD9P0ZDC4  mode=mocked)
  model calls: 2 of 2 served from the capsule, 0 unmatched
  tool calls (MCP call_tool, record.tool, ADK, Agents SDK, LangChain): 2 of 2 served, 0 live, 0 unmatched; 0 recorded on surfaces replay does not intercept
  network: 0 connect attempts from the replayed Python process — observed, not blocked; counted: IPv4/IPv6 connect() on Python sockets and datagrams sent with sendto/sendmsg (also on a direct _socket), not native code (grpcio, uvloop), Unix sockets or DNS lookups
  fidelity: faithful
    scope: the launched Python process and the Python children that reported in, the intercepted call surfaces, IPv4/IPv6 connect() on Python sockets, and the compared outputs; not proof that nothing else ran or was contacted
```

---

### nova diff \<capsule-a\> \<capsule-b\>

Structurally compare two run capsules. Smart-routed: if both arguments contain `@`,
falls back to the asset registry diff (v0.1 behavior).

Each argument is either a **run id** or a capsule directory path, resolved the same way
as [`nova replay`](#nova-replay-capsule). An incomplete capsule (its capture stopped part
way) is still compared, after one `warning: <capsule>: incomplete capsule: ...` line on
stderr per such capsule. A capture that recorded `capture_incomplete` is also reported in the
output, as below (**works today**).

**A side that cannot be taken at its word** *(works today)*. The comparison reads what is on disk
now. When either capsule fails its seal check (changed after sealing, or its seal removed), or
records `capture_incomplete` or `capture_tampered`, `nova diff` says so: a `warning:` line on
stderr per problem in every format, and a `::warning` annotation in `github-annotation`. The `json`
report then adds `trust` (`a` and `b`, each with `seal_check` (`verified`, `absent` or `invalid`),
`seal_reason`, `capture_incomplete` and `capture_tampered`) and `trust_warnings`; with
`--group-by` they sit beside `diff`. Both keys are absent when there is nothing to report, so
their absence does not mean a capsule is sealed. A seal or tamper warning does not change the exit
code: use [`nova verify`](#nova-verify-capsule) to gate on a seal. An unfinished capture does, under
`--assert-no-regressions` (see "unfinished captures" below).

```bash
nova diff 01HXAY7M5JZ8R7K4P9DPBYK2WX 01HYBZ8N6KA9S8L5Q0EQCZL3XY
nova diff ~/.novafabric/capsules/01HX.../ ~/.novafabric/capsules/01HY.../
nova diff cap-a/ cap-b/ --output-format json
nova diff cap-a/ cap-b/ --json            # identical to --output-format json
nova diff cap-a/ cap-b/ --output-format github-annotation
nova diff cap-a/ cap-b/ --assert-no-regressions
nova diff --group-by variant runs/arm-a/ runs/arm-b/
nova diff --group-by environment runs/prod-01/ runs/staging-01/
nova diff --environment production cap-a/ cap-b/
nova diff cap-a/ cap-b/ --graph-shape
nova diff cap-a/ cap-b/ --assert-same-shape
nova diff my-agent@v1.0 my-agent@v1.1 --output-format json
```

Environment gating, as run against a temporary `NOVAFABRIC_HOME` (capsule A captured with
`--environment production`, B with `--environment staging`):

```text
$ nova replay <A> --environment staging
replay refused: --environment staging required, but .../<A> recorded 'production'
$ echo $?
2
$ nova diff --group-by environment <A> <B>
Environment groups (ADR-0126, recorded deployment_environment):
  production: .../<A>
  staging: .../<B>
Cross-environment diff: production → staging
$ nova diff --environment production <A> <B>      # B recorded 'staging'
--environment production: .../<B> recorded 'staging'; both capsules must have ...
$ echo $?
2
```

Options:
- `--output-format {text,json,github-annotation}` — output format (default: `text`). Applies to capsule and `name@version` asset diffs alike. Tab-completion available via `nova --install-completion`.
- `--json` — exactly `--output-format json`, in every mode (capsule, `name@version`, `--media`, `--significance`). Combined with an explicit `--output-format text` or `github-annotation` it is a usage error (exit `2`). `--media` and `--significance` take `text` or `json` only; `--output-format github-annotation` with either is a usage error.
- `--assert-no-regressions` — exit 1 if the comparison finds any difference (a changed, added or removed entry in any section); the CI gate. See the exit codes below
- `--group-by variant` — **experimental** ([ADR-0116](./decisions.md)). Group the two capsules by their **recorded** A/B-variant attribution — the `(experiment_id, variant_id)` of the optional `variant` block — and label the diff as cross-arm (different groups) or within-arm (same group). A capsule without a `variant` block groups under `(no variant)`. Read-only over recorded facts: this never assigns variants and never mutates a capsule. Capsule paths only; `text`/`json` output only (`json` wraps the report in `{variant_groups, cross_arm, diff}`).
- `--group-by environment` — **experimental** ([ADR-0126](./decisions.md) P2). Group the two capsules by their **recorded** `deployment_environment` (the typed top-level field set by `nova capture --environment` / `NOVAFABRIC_ENVIRONMENT`) and label the diff cross-environment or within-environment. A capsule with no value — or one violating the `^[A-Za-z0-9._:-]{1,64}$` rule — groups under `(no environment)`; nothing is inferred. `json` wraps the report in `{environment_groups, cross_environment, diff}`. Same restrictions as `--group-by variant`.
- `--environment ENV` — **experimental** ([ADR-0126](./decisions.md) P2). Only compare capsules that both recorded `deployment_environment == ENV` (verbatim, case-sensitive). Fails closed: **exit 2** naming each capsule that recorded another value or none. An `ENV` outside the value rule is a usage error. Capsule paths only; not combinable with `--media`/`--significance`. `json` output adds `environment_filter`. To *list* capsules by environment use `nova query --where 'deployment_environment = production'` — `nova list` lists registry assets, which carry no deployment environment.

- `--graph-shape` — **experimental** ([ADR-0124](./decisions.md) P3). Rebuild both capsules'
  agent execution graphs (as `nova graph agent`) and append an additive `graph_shape` block:
  `same shape`, `shape changed` (node/edge deltas by structural path, e.g.
  `span:agent.turn[0]/tool_call:git[0]`, with record ids; capped at 50 per list with true
  totals), or `graph unavailable` with a reason. Reports each side's `graph_digest` (equal only
  for byte-identical graphs — it binds capsule id, record ids and timings) and an id/timing-
  independent `shape_digest` that decides "same shape". In `json` the block is a top-level
  `graph_shape` key; in `github-annotation` one `notice`/`error`/`warning` line. Never fails
  the diff. Capsule diffs only; not combinable with `--media`/`--significance`.
  Reconstruction is best-effort: a line of `model-calls.jsonl`, `tool-calls.jsonl` or
  `trace.jsonl` that is not JSON, or not a JSON object, is skipped. Each built side reports
  those lines per file in `graph_shape.a|b.skipped_malformed_lines`
  (`{"model_calls", "tool_calls", "trace"}`, zeros included; `{}` on an unavailable side).
  Any non-zero count gets a `warning: graph shape: skipped N malformed line(s) in … of run A|B`
  line on stderr, a line in the text block and a `::warning` annotation, and the shape then
  covers only the records that parsed ([ADR-0303](./decisions.md) Amendment 2). A source file
  that cannot be read or is not UTF-8 makes that side `graph unavailable`.
- `--assert-same-shape` — **experimental**. Implies `--graph-shape`; CI gate on the shape.
  Exits `2` when a graph is unavailable **or** either side skipped a malformed source line,
  checked before the shape verdict, so a shape over partial records is never certified as the
  same (`0`) or reported as a change (`1`).

Exit codes (capsule and `name@version` asset diffs, [ADR-0303](./decisions.md)):

| Code | Meaning |
|---|---|
| `0` | The comparison was made and found no difference — or found one, but no gate flag was given (the diff only reports) |
| `1` | The comparison was made and found a difference: `--assert-no-regressions` saw a changed, added or removed entry in any section (checked first), or `--assert-same-shape` saw a shape change. `1` means nothing else |
| `2` | The comparison could not be made: a capsule ref that does not resolve, an unreadable capsule file or a malformed `capsule.yaml` or `env.lock` (with or without a gate flag; see below), an asset ref not in the registry, a usage error, `--environment` excluded a capsule, `--assert-same-shape` could not build a graph for either capsule or skipped a malformed graph-source line (fail closed, checked before the shape verdict), or `--assert-no-regressions` read a capsule with malformed record lines (checked before any difference; see below) or, with no other difference, found keyed content digests that cannot be compared, or listed no difference under an approximate alignment |
| `3` | `--significance` only: a significant regression (SPRT `accept_h1`) |

A gate that only needs "pass or fail" can test for non-zero; one that must tell "the runs
differ" from "there was nothing to compare" tests for `1` and `2`. Before ADR-0303 an
unresolvable capsule ref or unknown asset ref exited `1`, the same code as a difference. The
same table is printed by `nova diff --help`. `--graph-shape`/`--assert-same-shape` only append
a block; without them, no graph-shape output appears.

The `json` report carries the gate's verdict as a top-level boolean `has_changes`, so a CI step
that keeps `diff.json` does not re-derive it from the counts. `has_changes: false` only means that
no change was found. The top-level boolean `complete`, always present, says whether that is
conclusive: it is `false` exactly when `--assert-no-regressions` would exit `2` because the
comparison establishes no verdict (record lines were skipped as malformed, or nothing is listed and
the alignment is approximate or some content cannot be compared), so a CI step need not know the
reasons. Each model-call pair also carries `provider_changed`, `params_changed` and
`changed_params` (the sorted `gen_ai.request.*` parameter names that differ), and `status_changed`
with `status_a`/`status_b`: a model call that failed on one side only, or failed with another
error type, is a change even when its request and recorded choices are the same.

**Long runs: approximate alignment** *(works today)*. Calls are paired by a longest-common-subsequence
match, which costs the square of the call count when a few tool names or requests repeat and the runs
differ. That match has a fixed work limit, reached for example at about 4,400 calls of one repeated
tool or 6,300 calls of three tools ([measurements](ops/dashboard-scale.md)). Under it the pairing is
exact. Over it a single forward pass pairs the calls, and every output says so: the `json` report adds
`approximate_alignment`, a list of the affected streams (`model_calls`, `tool_calls`), and its
`first_divergence` adds `"approximate_alignment": true`; the text output has an
`Alignment approximate` line; `github-annotation` adds a `::warning`; and stderr carries a warning in
every format. The keys are absent when the alignment is exact. Which calls are paired, and the
changed, added and removed counts, may then differ from an exact alignment. An approximate comparison
that lists no difference does not establish that the runs agree, so it is treated as incomplete: the
verdict reads `No differences found in the records that parsed; the comparison is incomplete.` and
`--assert-no-regressions` exits `2`. With a difference listed it exits `1`. In the `json` report
and `GET /api/diff`, `has_changes` stays `false` there and `complete` is `false`, so a CI step that
reads the file must check both.

**Generic-wire calls (ADR-0324).** A call recorded at the HTTP level for a registry model host
(raw `httpx`/`requests`, no SDK) has no parsed messages or choices. Its request is compared by
the recorded match key (method, path and a digest of the query and body) and its reply by the
recorded body: as JSON, as Server-Sent Events event by event, or as text (a body or event nested
too deeply to parse is compared as its raw text). Fields that differ on
every call to the same model (`id`, `created`, `usage`, `system_fingerprint` and similar) are
left out, so a rerun that got the same answer is not a change. A reply recorded on one side only
counts as changed. Before v0.111.0 these calls compared as unchanged whatever the reply (#490).

**First divergent step (works today).** When the two runs differ, the `text` report names the
earliest model or tool call where they stop agreeing, right under the counts, and the `json`
report carries it as an additive top-level `first_divergence` (`null` when the call streams
agree; the key is always present):

```text
Diff: run-a → run-b
  changed=1  added=0  removed=0
  First divergence: step 2 model_call changed (response) [A #2 MC-2; B #2 MC-2]
    (step counts model and tool calls, by started_at)
```

```json
"first_divergence": {
  "index": 2, "index_a": 2, "index_b": 2,
  "stream": "model_calls", "event_type": "model_call",
  "reason": "changed", "aspects": ["response"],
  "record_id_a": "MC-2", "record_id_b": "MC-2",
  "timeline": "started_at"
}
```

- `index` is a 0-based **step**: the smaller of `index_a` (the call's position in run A) and
  `index_b` (in run B). A call added in B has `index_a: null`; one removed has `index_b: null`.
- `timeline: started_at` — every compared call in both runs recorded a parseable
  `started_at`, so model and tool calls are merged chronologically per run and the step counts
  both. `timeline: per_stream` — some call lacks `started_at`, so no cross-stream order is
  recorded: the step counts records of that stream only, the stream with the smaller position
  is reported (a tie goes to the model call), and that choice is **not** a claim about which
  happened first. The text line says which (`step counts model_calls records only`).
- `reason` is `changed`, `added` or `removed`; `aspects` lists what changed in a changed pair
  (`request`, `response`, `provider`, `params` for a model call; `arguments`, `result`,
  `status` for a tool call). `record_id_a|b` are the `model_call_id` / `tool_call_id`.
- Only model and tool calls are events here. A diff whose only differences are in the
  environment or output sections has `first_divergence: null`, and the text line reads
  `First divergence: none in model or tool calls` even though the counts line above it can
  show `changed=1`. Model calls count logical calls only
  (ADR-0305 transport records are not steps), and skipped malformed lines take no position.
- Order-only differences are not reported: calls that pair by span id (model calls) or by tool name
  and arguments (tool calls) and match in content (for example the same calls recorded in a different order) are unchanged
  pairs, exactly as in the existing alignment, so `first_divergence` is `null` for them.
- In the text report, record ids are shown on one line, with non-printable characters
  (controls, bidi and zero-width marks, line separators, lone surrogates) replaced by `?` and
  capped at 80 characters. The `json` report carries them unmodified. `nova verify` shows the
  paths on its `modified:`, `missing:`, `not covered` and `First divergence` lines the same
  way, with a 240-character cap.
- Exit codes are unchanged; `github-annotation` output does not carry the field.

Diff sections: environment (Python, OS), model calls (logical calls only — the wire hook's
`transport` records under an SDK call are not paired, so one changed prompt is one changed
pair, ADR-0305; a `parent_span_id` unique on both sides first, then sequence position anchored on identical requests; a pair is changed when the
provider, request model, messages, any recorded request parameter or the response choices
differ — the parameters are every other `gen_ai.request.*` attribute capture recorded
(`temperature`, `top_p`, `top_k`, `max_tokens`, `seed`, `stop_sequences`, the penalties,
`choice.count`), and one recorded on one side only counts as changed, [ADR-0303](./decisions.md)
Amendment 2), tool calls (exact
`tool_name` + argument hash, each call used once, then position with the same tool name),
and output files — every regular file under `outputs/`, recursively, keyed by its
capsule-relative path (`outputs/reports/summary.json`) and compared by SHA-256. Symlinks under
`outputs/` are skipped and never followed, the same rule the sealed evidence digests use.

"Any difference" has one definition — a changed, added or removed entry in any section — and
every surface uses it: `--assert-no-regressions` exits 1 on it, the `text` output prints
`No differences found.` only without it, and `github-annotation` emits every line at
`error` level when it holds (an added- or removed-only diff included) and a single `notice`
when it does not. Annotation messages escape `%`, CR and LF (`%25`, `%0D`, `%0A`), so a
workload-chosen file name or tool name cannot start a second workflow command. In the `text`
report every value read from a capsule (run ids, span ids, tool names, output paths, replay
placeholder kinds, environment values) is shown on one line, with non-printable characters
replaced by `?`, ids and tool names capped at 80 characters, and paths, run ids and
environment values at 240. So a tool name holding a newline cannot print a fake
`No differences found.` line, and an ESC cannot reach the terminal. The `json` report
carries the values unmodified.

**Malformed record lines are never skipped silently** ([ADR-0303](./decisions.md) Amendment 1).
A non-blank line of `model-calls.jsonl` or `tool-calls.jsonl` that is not UTF-8, not JSON, or
JSON that is not an object takes no part in the comparison, so the diff is incomplete. Each
such file gets a `warning: skipped N malformed line(s) in … of run A|B (…)` line on stderr in
every output format; the `text` report lists them under `Skipped (not compared):` and says
`No differences found in the records that parsed; the comparison is incomplete.` instead of
`No differences found.`; `github-annotation` adds one `::warning` line per file; and `json`
always carries the counts per side and file:

```json
"skipped_malformed_lines": {
  "a": {"model_calls": 0, "tool_calls": 0},
  "b": {"model_calls": 2, "tool_calls": 0}
}
```

Without a gate flag the diff still exits `0`. Under `--assert-no-regressions` it exits **`2`**,
"cannot compare", before `has_changes` is consulted: a skipped line can be the very record an
"added" or "removed" entry on the other side would have paired with, so neither "the runs
differ" (`1`) nor "they do not" (`0`) is established. Repair or re-capture the capsule.

**An unreadable or malformed `capsule.yaml` or `env.lock` is "cannot compare"**
([ADR-0303](./decisions.md) Amendment 2). When either file exists but cannot be read, is not
UTF-8, is not YAML, or has a top level that is not a mapping — or when two differing `env.lock`
files have a `python`/`host` section that is not a mapping — `nova diff` prints one line on
stderr and exits **`2`** in every output format, with or without a gate flag, and prints
nothing on stdout:

```text
cannot compare: runs/run-02/env.lock: not valid YAML at line 2, column 1. Repair or re-capture the capsule (exit 2).
```

The same applies to a `model_calls.jsonl`, `tool_calls.jsonl` or `outputs/` file that cannot
be read, and to an `outputs/` directory that cannot be listed.

**Keyed content digests from OTLP ingest (works today).** An OTLP-ingested call whose content
was withheld carries keyed digests instead (see the user guide's OTLP section). `nova diff`
compares them only when both calls' digests use the same `key_id`: equal digests are unchanged,
different digests are a change (aspect `content`). Digests from two installations (different
`key_id`) or a missing digest establish neither, so the pair gets `content_not_comparable`
with the reason, the JSON report counts them in `content_not_comparable`, the text verdict says
"No differences found in what could be compared; the content of N call(s) is not comparable.",
and `--assert-no-regressions` exits **`2`** when nothing else differs.

**How the run ended, the answering model, and unfinished captures (works today).**

- The two manifests' `status` and `exit_code` are compared, each when both record it. A
  difference is listed with the environment changes as `run.status` / `run.exit_code`, so a run
  that failed is not "no differences" even when every recorded call matches.
- A model-call pair whose `gen_ai.response.model` differs (recorded on both sides) has
  `response_changed`: an alias in the request can be answered by another snapshot.
- A failed model or tool call whose `error.message` differs has `status_changed`, even with the
  same error type. A message holding a request id or a time therefore counts as a change. A record
  whose content was withheld is compared by its keyed digests instead.
- A model-call pair whose `gen_ai.response.finish_reasons` differ (recorded on both sides) has
  `response_changed`.
- A boolean is never equal to a number (`false` is not `0`) in arguments, results, messages,
  parameters and asset spec fields. `1` and `1.0` stay equal.
- When a capture did not finish (`metadata.capture_incomplete`, or record streams with no
  `capsule.yaml`), records may be missing. With nothing else different, `complete` is `false`,
  `--assert-no-regressions` exits **`2`**, and the `json` report adds `incomplete_captures`
  (`["a"]`, `["b"]` or both).

A missing or empty file is still read as absent (older capsules lack fields). Unlike a
malformed record line, which leaves the rest of the comparison meaningful, these files say
which run it is and what it ran on, so no partial report is printed. `GET /api/diff` answers
`422` with the same message. Before, the parse error escaped as a traceback, which Python
exits with `1`, the "found a difference" code.

**Asset refs.** With two `name@version` refs the command compares the two registered specs
field by field (nested keys flattened to dotted paths). `--output-format` applies: `json` is
the document `nova asset diff --output-format json` emits — `ref_a`, `ref_b`, `identical`,
`added`, `removed`, `changed` (`{"from", "to"}` per key) — plus `has_changes`; a key present
on only one side is added or removed even when its value is `null`. `github-annotation` emits
one escaped `::error` line per differing field, or a single `::notice` when there is none.
`text` prints `--- ref_a`, `+++ ref_b` and one `key: before → after` line per field
(`(absent)` for a missing key). `--assert-no-regressions` exits `1` on any differing field in
every format. `--group-by`, `--environment` and `--graph-shape` do not apply to asset refs.

---

## Diagnose commands (gap-006, ADR-0084)

### nova diagnose \<run-id\>

Attribute a **failed** run to its most likely responsible step, and label the failure
with an `AgentErrorTaxonomy` category. Runs *over* the existing lineage / causal graph
plus the captured trace — it reads `capsule.yaml`, `trace.jsonl`, `tool-calls.jsonl`, and
`model-calls.jsonl`, and (when present) the lineage store's parent/child edges. It is
read-only and writes nothing.

```bash
# Diagnose a failed run in the default capsule directory
nova diagnose run-2026-06-11-abc123

# Diagnose a capsule stored elsewhere, as JSON for tooling
nova diagnose run-xyz --capsule-dir ./capsules --output json
```

Options:
- `--capsule-dir PATH` — capsule storage directory (defaults to `$NOVAFABRIC_CAPSULE_DIR`).
- `--output {text,json}` — output format (default: `text`).
- `--intervene` — **experimental (ADR-0101)**: verify the top hypothesis with a
  counterfactual intervention replay and record an evidence-based verdict (see below).
- `--search-root-cause` — **experimental (ADR-0101 §NF-018)**: search for the earliest
  step whose correction flips the outcome (see below).
- `--max-interventions N` — bound on how many causal-root candidates
  `--search-root-cause` will test (default: `8`, hard ceiling: `50`). Only with
  `--search-root-cause`.
- `--replay-dir PATH` — base directory for the intervention replay output
  (default: `$NOVAFABRIC_HOME/replays`). Only with `--intervene` or `--search-root-cause`.

Damaged capsules: a `capsule.yaml` that is not a YAML mapping (a syntax error, a list, a
plain string) prints one `error:` line and exits 2, like an unusable capsule file. A
stream line that cannot be parsed as a JSON object (for example a write cut off by the
crash being diagnosed) is skipped and counted: the JSON output's
`skipped_malformed_lines` maps each stream to its count, and the note says that a
failing step on such a line is not in the ranking. A run whose only readable records
hold no error says "No error signal found in the lines that could be parsed", not "in
capsule".

Algorithm (ADR-0084): decompose the run into ordered steps (src-411 module
decomposition); a **coarse pass** scores each erroring step by explicit error signal,
**earliest-root-cause bias** (src-411 — an earlier error outranks a later downstream
symptom), and **causal-depth bias** (src-413 — a downstream `delegated_to`/`spawned`
step outranks its coordinator ancestor); a **fine pass** picks the single responsible
step and labels it. The run's own root span (the manifest's `trace_root_span_id`, with
no parent), which is marked `error` whenever the run fails, records the outcome rather
than a step: it is left out of the ranking and of the `--search-root-cause` back-trace
while any other step has an error, so the calls recorded under it can be ranked. When it
is the only error, it is the answer.

`AgentErrorTaxonomy` categories: `MEMORY`, `REFLECTION`, `PLANNING`, `ACTION`, `SYSTEM`,
`UNKNOWN`. Scores are **relative ranking weights, not calibrated probabilities**. A run
with no error signal yields `UNKNOWN` and no fabricated culprit (exit 0); an unknown run
id exits 1. Text output prints run ids, step names and other capsule values literally: a
`[` or `]` in them is shown as is, never read as terminal styling.

**Hypothesis verification — `--intervene` (experimental, ADR-0101).** For the **top
hypothesis only**, `nova diagnose` auto-synthesizes an `InterventionSpec` (ADR-0086),
replays the capsule counterfactually under mocked semantics (recorded model responses are
served; a model request with no recorded answer is refused; tools run live), and appends a
verification block — hypothesis, intervention applied, original vs counterfactual
outcome, and an **evidence-based verdict, never guessed**:

```bash
nova diagnose run-xyz --capsule-dir ./capsules --intervene --output json
```

- `CONFIRMED` — the intervention replay re-executed the capsule's command and the
  original failure flipped to success (exit code 0).
- `REFUTED` — the re-execution still failed after the intervention.
- `INCONCLUSIVE` — the flip is not measurable; the reason is always recorded (no
  hypothesis, the original run did not fail, the hypothesis class is not auto-mappable,
  the capsule has no re-executable command, or the replay aborted). Also when the re-run
  cannot carry a verdict: a model call was refused or sent live, the process was not observed,
  a live network connection was opened (loopback included), or a child process went
  unobserved. Connections native code opens itself, Unix sockets and DNS lookups are
  [not detected](architecture/replay-modes.md#the-mocked-replay-contract-adr-0300-adr-0304).
  And when the command succeeded but the replay's own capsule could not be masked and was
  removed. When both apply, the reason names the first.

The auto-mappable subset in this slice is **model-call hypotheses only**: the corrective
edit clears the error signal at the implicated model call via a `mutate_payload`
substitution. Tool/span/run hypotheses report an honest
`cannot auto-intervene for this hypothesis class` reason. The intervened output capsule
is hard-marked `replay_mode: intervention` and referenced from the verdict block.
Fidelity bound (ADR-0086): the verdict tests control-flow and downstream handling of the
recorded run, not fresh model behavior. Without `--intervene`, `nova diagnose` remains
read-only and its output is unchanged (an unverified hypothesis is never presented as a
proven root cause).

**Counterfactual root-cause search — `--search-root-cause` (experimental, ADR-0101
§NF-018).** Widens `--intervene` from testing only the top hypothesis into a search: it
sweeps the §NF-019 causal-root candidates — already ranked shallowest/earliest-first,
which is exactly the pruning the ADR calls for over a naive linear sweep of every step —
running a bounded number of intervention replays (default `--max-interventions
8`, hard ceiling `50`) until one confirms an outcome flip. The first `CONFIRMED` candidate
is the decisive root cause; every attempt (confirmed, refuted, or honestly unmappable) is
recorded, so the search itself is auditable, not just its winner:

```bash
nova diagnose run-xyz --search-root-cause --max-interventions 5 --output json
```

Same auto-mappable subset as `--intervene` (model-call hypotheses only). When no
candidate flips the outcome within the bound, the result says so explicitly
(`bounded: true`) rather than silently looking exhaustive. Composes with `--intervene` —
both flags can be passed together.

---

## Offline metrics query (experimental, ADR-0129)

### nova query (experimental, ADR-0129)

Aggregate metrics across **many local Run Capsules** with a small, bounded,
declarative query — offline, no server, no network, no raw SQL, and it **never
writes to your capsules**. (Since ADR-0225 it does maintain a derived index under
`$NOVAFABRIC_HOME`; the capsules themselves stay untouched, which is the property
that matters — see the persistent-index note below.) The
grammar is a closed allow-list (spec: `capsule-query-dsl-v0`): exactly four
clauses (`select`, `where`, `group_by`, time window); anything outside the
allow-list is a hard parse error. Metrics are the *already-recorded* facts —
cost from the capsule's recorded `nova.cost` (ADR-0066), tokens/latency from
`model-calls.jsonl`, eval scores from `scores.jsonl` — never recomputed.

```bash
# How many capsules are on disk?
nova query --select 'count()'

# Average cost and run count of one asset in production, per model, last 7 days
nova query \
  --select 'avg(cost) AS avg_cost, count() AS runs' \
  --where 'asset = summarizer AND deployment_environment = production' \
  --group-by model --since 7d --json

# p95 latency by run status
nova query --select 'p95(latency) AS p95_ms' --group-by status

# The same query as a saveable JSON/YAML object (flags override file fields)
nova query --query-file q.yaml --capsule-dir ./capsules
```

Options:
- `--select EXPR[, EXPR…]` — **required** (here or in the query file). Aggregates:
  `count()`, and `sum`/`avg`/`min`/`max`/`pXX` (percentile, e.g. `p95`) over
  `cost`, `total_tokens`, `prompt_tokens`, `completion_tokens`, `latency`, or
  `score[<name>]` (eval scores are per named metric — bare `score` is rejected).
  Optional `AS alias`.
- `--where 'FIELD OP VALUE [AND …]'` — filters over the allow-listed dimensions
  `asset`, `deployment_environment`, `variant`, `log_level`, `model`, `model_id`,
  `status`, `tag` with operators `=`, `!=`, `<`, `<=`, `>`, `>=`, `IN (...)`.
  `AND` only (no `OR`/nesting in v0): a second predicate joined by `and`, `or`, `&&` or `||` is a
  parse error, so quote a value that really contains those words and an operator. `log_level`
  comparisons use severity order
  (`debug < info < warn < error`) over the per-observation severity recorded on
  model-call records (ADR-0127); a record without `log_level` reads as `info`.
  Score rows carry no model, so a `model` or `model_id` filter on a query that aggregates
  `score[<name>]` is refused; filter scores by run-level dimensions such as `asset`.
- `--group-by DIM[,DIM…]` — group by the same allow-listed dimensions.

A `cost` aggregate over calls recorded in more than one currency is `null` (nothing is
converted); the table warns on stderr and the JSON adds `mixed_currency_aggregates`
(`alias`, `group`, `currencies`). Group or filter so each group holds one currency to
get figures (works today). A cost with no currency is read as USD.
- `--since 7d|24h|P30D|<RFC 3339>` / `--until <RFC 3339>` — time window over the
  capsule `created_at` (since inclusive, until exclusive; default: all history → now).
  A window whose `since` is not before its `until` is refused (exit 1, "empty time
  window"), never answered with 0 rows.
- `--limit N` — max result rows (default 100, hard ceiling 10 000; group
  cardinality is also capped at 10 000 — a pathological `group_by` is refused).
- `--order-by '<alias> [asc|desc]'` — sort before truncation (default: first
  select, descending), so a `--limit` top-N is stable.
- `--query-file q.json|q.yaml` — the equivalent query object; flags override its
  fields. `nova view save --query-file` saves this same form as a view (ADR-0130, experimental).
- `--json` — the canonical machine-readable result (the default table is a
  rendering of it): `columns`, `rows`, `row_count`, `truncated`, `time_window`,
  and an `index {engine, built_at, capsule_count}` provenance block.
- `--capsule-dir PATH` — capsule storage directory (defaults to `$NOVAFABRIC_CAPSULE_DIR`).
- `--rebuild-index` — discard the cached rows and rebuild them from a full scan.
- `--no-cache` — ignore the persistent index entirely and scan every capsule.
  The authoritative answer, and slower.

**The persistent index (ADR-0225).** Since the cache landed, a capsule is
re-parsed only when it has actually changed, which is worth roughly **5×** on the
scan (measured: 1841 ms → 375 ms at 10,000 capsules). Two things follow:

- `nova query` **writes to `$NOVAFABRIC_HOME/query-index.db`**. It is a command
  that previously wrote nothing at all, so this is called out rather than left to
  be discovered. **Your capsules are still never written to** — they are signed
  evidence, and the cache deliberately lives outside them.
- A cache that is missing, stale or damaged costs you time, never correctness:
  any problem falls back to the full scan. If you ever suspect it, `--no-cache`
  gives the authoritative answer and `--rebuild-index` replaces the stored rows.

Semantics: `count()` counts **distinct capsules**; other aggregates run over the
matched model-call records, skipping capsules where the metric is absent (SQL
null semantics); a dimension a capsule never recorded matches no filter. Empty
result is `rows: []`, exit 0 — not an error. Parse errors exit 2; execution
errors exit 1.

A capsule that cannot be indexed (no parsable `created_at`, or an unreadable manifest,
model-call or score record) does not fail the query. It is left out of every figure and named:
the table output warns on stderr, and the JSON result gains
`unusable_capsules: {total, capsule_ids}` (directory names, the first 100; absent when nothing
was skipped). With `--scope root|tree` the tree is then reported as incomplete. `nova view run`
and the dashboard's query panel, filter bar and widgets report the same.
[`nova drift collect`](#nova-drift-collect-experimental-adr-0147) still refuses such a store
for its window-based outputs, because a sample with a run left out would read as evidence.

Aggregation runs on an in-process index, built fresh on each query. **The
default engine is stdlib SQLite**, even when DuckDB is installed. Measured
(ADR-0222 OQ-3, maintainers' benchmark, not published), DuckDB reaches only
*parity* — 0.86× at 1,000 capsules, 1.00× at 20,000 — because the capsule
directory scan is 86-89% of total query time and the index build is ~3%. SQLite
needs no extra dependency and ties or wins everywhere measured, so it is the
default. Results are identical either way, and the engine actually used is
reported in `index.engine`.

> DuckDB's fast path needs `pyarrow`, which `[query]` deliberately does not
> install (~154 MB, for no measurable gain here). `[scale]` and `[serve]`
> include it. With DuckDB selected but pyarrow absent, the index build falls
> back to a row-by-row insert that is ~20× slower than SQLite, and says so once
> in the log.

To use DuckDB anyway (it needs `pip install 'novafabric[query]'`):

```bash
NOVAFABRIC_QUERY_ENGINE=duckdb nova query --select 'count()' --group-by model
```

If that variable is set but DuckDB is not installed, the query still runs on
SQLite and logs a warning naming the extra — a read-only query is never failed
over an engine preference.

#### Derived metrics — `ratio()` (ADR-0236, experimental)

`ratio(<operand>, <operand>) [AS alias]` divides one selected aggregate by another. Operands name
other select items in the same query, by explicit alias or by canonical expression text:

```bash
nova query --select "count(), sum(cost), ratio(sum(cost), count()) AS cost_per_run"
```

⚠ **Undefined is not zero.** A zero denominator, or an absent numerator or denominator, yields
**no value** — not `0`. *"0 errors out of 0 runs" is not a 0% error rate; it is no information*,
and charting it as 0% would invent a data point that never existed. A measured zero over a
non-zero denominator is still reported as `0`.

Both operands must be selected in the same query, and a ratio cannot take another ratio as an
operand.

ⓘ **Not yet expressible:** a per-aggregate filter, e.g. `ratio(count where status:error, count)`
for an error rate. The DSL's `where` is plan-level; a per-aggregate `where` is a separate decision
(recorded in ADR-0236's implementation status).

#### Filter scope over the capsule tree — `--scope` (ADR-0233, experimental)

When a filter matches something inside a distributed run's capsule tree, there are three
defensible answers, and `--scope` names them:

| `--scope` | Returns | Answers |
|---|---|---|
| `node` *(default)* | the matching capsules | "which capsules failed?" |
| `root` | root capsules whose tree contains a match | "which runs were affected?" |
| `tree` | every capsule in any tree containing a match | "what was happening around the failure?" |

```bash
nova query --select 'count()' --where 'status = error' --scope root
```

Scope is part of the **query plan**, not a display option — so a dashboard view using it is
reproducible from the CLI, and it round-trips through `--query-file`.

⚠ **An incomplete tree is reported as incomplete.** The JSON result carries a `tree_scope` block:

```json
{"scope": "tree", "capsules_selected": 7, "expansion_truncated": false,
 "complete": false,
 "incomplete_reasons": ["parent2: 2 of 3 children have arrived, so this tree is still filling"]}
```

A tree that renders as whole while children are still in flight is a wrong answer presented
confidently, so children still arriving, orphan placeholders, a parent capsule that is not in the
directory, and capsules falling outside the query's time window are each named. When the parent is
absent, `tree` still returns the other children of that parent, and `root` returns the topmost
capsules that are present. Expansion is capped at 5,000 capsules; exceeding it sets
`expansion_truncated` rather than silently dropping capsules. The table output cannot carry the
block, so an incomplete tree prints a `Warning: tree scope is incomplete: …` line on stderr
naming each reason; the table on stdout is unchanged.

ⓘ Using `--scope` for the first time after upgrading rebuilds the query index — the indexer now
extracts the parent/child fields the scopes need.

### nova view (experimental, ADR-0130)

Saved views: name a `nova query` once, persist it as a small human-readable
file, and re-run it anywhere. A view is **data, not code** — a verbatim
ADR-0129 query object plus optional advisory display preferences, stored one
file per view under `.novafabric/views/<view_id>.yaml` (JSON equally valid;
override the directory with `--views-dir` or `NOVAFABRIC_VIEWS_DIR`). View
files are meant to be committed to the project repo: sharing a view is
committing a file, reviewing a view is reading a diff. No server, no network.
Wire contract: `schemas/saved-view.schema.json`; spec: `saved-views-v0`.

```bash
# Save a query under a name (validated fail-closed at save time)
nova view save failed-runs-7d \
  --select 'count() AS runs' --where 'status = error' --since 7d \
  --description 'Failed runs, last week' --tags 'triage'

# Re-run it — exactly `nova query` over the stored query
nova view run failed-runs-7d --json

# Manage views
nova view list
nova view show failed-runs-7d
nova view rm failed-runs-7d
```

Subcommands:
- `nova view save NAME` — persist the given query under `NAME`. Accepts the
  same query flags as `nova query` (`--select`, `--where`, `--group-by`,
  `--since`, `--until`, `--limit`, `--order-by`, `--query-file`); the query is
  compiled through the ADR-0129 parser **before** anything is written — an
  invalid query exits 2 and no file is created. The stored query is the
  normalized query object (the same one `nova query --json` echoes back).
  `--view-id` sets an explicit slug id (otherwise derived from `NAME`:
  lowercase, non-alphanumeric runs collapsed to `-`); `--description`,
  `--columns`, `--sort 'FIELD [asc|desc], …'`, `--format table|json|csv`, and
  `--tags` set optional metadata and advisory display preferences; `--created-by`
  records an author (never inferred); `--json` writes a `.json` file instead of
  YAML. An existing `view_id` is refused unless `--force` (which preserves
  `created_at` and sets `updated_at`). On success the command prints the file
  path and the view's **content hash** (`view_hash`, `sha256:` over the
  canonical definition — name, query, display, tags; timestamps and author
  excluded) so a report can record exactly which view version produced it.
- `nova view run NAME` — load the view (by id or name) and execute its stored
  query via the ADR-0129 engine; semantically identical to `nova query` with
  the same clauses (invariant I2). `--capsule-dir`, `--json`, and
  `--format table|json|csv` behave as on `nova query`; a command-line format
  always overrides the saved `display.format` (display preferences are
  advisory, invariant I3 — `display.columns`/`display.sort` shape the table/CSV
  rendering only, never the canonical JSON, and never which capsules match).
  The JSON result is the `nova query` result plus a
  `view {view_id, name, view_hash}` provenance block. A stale view whose query
  no longer parses fails loudly (exit 2), never silently. Table and CSV output
  cannot carry the JSON's `truncated`, `tree_scope` and `unusable_capsules`
  fields, so a result cut at the view's `limit`, a scoped view whose capsule tree
  is incomplete, or a skipped capsule prints a `Warning:` line on stderr for each
  (stdout stays clean CSV).
- `nova view list` — list saved views (`view_id`, name, description, tags);
  `--json` adds `view_hash` per view. An empty or missing views directory
  prints `(no views)`, exit 0. Corrupt view files are skipped with a warning —
  a broken view never blocks any other operation.
- `nova view show NAME` — print the stored view without executing it (YAML,
  with `view_hash` and path as trailing comments; `--json` for machine output).
- `nova view rm NAME` — delete the view's file.

Exit codes: parse/validation errors (bad query, bad `--view-id`, bad
`--format`) exit 2; missing/corrupt view, existing view without `--force`, and
execution errors exit 1; an empty result set exits 0.

### nova trend (experimental, ADR-0131)

Compute an **offline trend report** — one metric (`cost`, `score:<name>`, or
`latency`) bucketed by `day` / `week` (UTC calendar buckets) or `asset`
(categorical) over the local capsule directory. A read-only **snapshot
artifact**, never a live monitor: no server, no network, no thresholds, no
notifications (the "act on a threshold" concern is the ADR-0136 budget gate).
Runs on the ADR-0129 extraction/filter path; spec: `trend-report-v0`
(`schemas/trend-report.schema.json`).

```bash
# Weekly cost over the last 60 days (TrendReport JSON to stdout)
nova trend --metric cost --group-by week --since 60d

# Daily GAIA score, written to a file
nova trend --metric score:gaia --since 14d --json trend.json

# p99 latency per asset, plus a single self-contained static HTML artifact
nova trend --metric latency --stat p99 --group-by asset --html trend.html

# Use a saved view (ADR-0130) as the capsule selector
nova trend --metric cost --view prod-summarizer
```

- `--metric cost|score:<name>|latency` — exactly one metric per report (v0).
  Cost sums the recorded `nova.cost` amounts (USD; a capsule with an
  unresolvable currency is skipped with a warning, never silently converted);
  `score:<name>` averages the named suite from `scores.jsonl`; latency takes a
  point statistic per bucket (`--stat p50|p95|p99|mean`, default `p95`,
  latency only).
- `--group-by day|week` emits **every** calendar bucket in the `--since`
  window — a bucket with no capsules appears as an explicit gap
  (`value: null`, `n: 0`), never dropped. `--group-by asset` is categorical
  (`bucket_start: null`, ordered by asset id; capsules without an asset fall
  under `(none)`).
- `--since` (default `30d`) / `--until` (default now) bound the input window.
  `--since` must resolve to a time before `--until`; an empty or inverted
  window is a usage error (exit 2) that names both resolved bounds.
- `--view NAME` runs a saved view's `where` clause as the capsule selector;
  `view` and `filters` are echoed into the report for provenance. `--views-dir PATH` reads
  views from another directory (default: `$NOVAFABRIC_VIEWS_DIR`, else `./.novafabric/views`).
- `--capsule-dir PATH` — capsules to read (default: `$NOVAFABRIC_CAPSULE_DIR`, else
  `$NOVAFABRIC_HOME/capsules`).
- Output: canonical `TrendReport` JSON to stdout by default; `--json FILE`
  writes it to a file; `--html FILE` also writes **one** self-contained static
  HTML file — inline CSS, a stdlib pre-rendered inline SVG chart (line for
  time, bars for asset; gaps render as visible breaks), the exact JSON
  embedded inline, **no JavaScript and zero external requests** (opens from
  `file://`).
- Unreadable capsules and capsules missing the metric are tallied in
  `skipped_count` with a warning — the report is never aborted by one bad
  capsule. An empty directory, or a window no capsule falls in, succeeds with
  an empty series.

Exit codes: usage errors (unknown metric/group-by, `--stat` on a non-latency
metric, unparsable or pathological window) exit 2; runtime errors (missing
capsule directory, unresolvable saved view, a `--json`/`--html` path that cannot
be written — a directory, a path under a regular file, no permission) exit 1;
an empty result exits 0.

---

## Capsule content search (experimental, ADR-0204)

### nova search (experimental, ADR-0204)

Full-text search over the **redacted** text of local run capsules — "which run
mentioned invoice INV-2291?", "where did the agent call `rm -rf`?". Local-first:
reads the registry DB (SQLite FTS5) and capsule directory directly, no server
needed. The index is populated automatically when capsules are ingested by
`nova serve` / `nova ingest-capsule`; pre-existing capsules need one backfill.

```bash
nova search "invoice INV-2291"                 # all terms must match (AND)
nova search "rm -rf"                           # operators match literally
nova search "inv*"                             # trailing * = prefix search
nova search "429" --status failure --json      # filter + machine output
nova search "timeout" --stream trace           # restrict to one stream
nova search --reindex                          # backfill/repair the index
nova search --reindex --all                    # force full re-extraction
```

Options:
- `--limit N` (default 20, max 200) — max runs returned.
- `--json` — emit results as JSON (same item shape as the API `matches`).
- `--since` / `--until` / `--status` — filter on the run metadata index.
- `--stream {model-call-messages|tool-call-arguments|trace|capsule-yaml}` —
  restrict to one source stream.
- `--reindex [--all]` — idempotent backfill/repair from the capsule directory;
  also garbage-collects rows for deleted capsules. `--all` forces
  re-extraction of already-indexed capsules. A capsule directory that does
  not exist or cannot be listed exits `2` and changes nothing, rather than
  reading as "every capsule was deleted" and emptying the index.
- `--capsule-dir` / `--db-path` — override the standard locations.

Guarantees (ADR-0204): only **post-redaction** capsule bytes are indexed, and
the corpus is a strict subset of the secret scanner's targets
(`model-calls.jsonl`, `tool-calls.jsonl`, `trace.jsonl`, `capsule.yaml`);
query input is quoted before it reaches the FTS5 MATCH grammar, so `OR`,
`NEAR`, `-`, `:` match literally. `NOVA_CONTENT_INDEX=off` disables indexing
at ingest.
One run is indexed in part when it is over the
[limits on one run](user-guide.md#environment-variables). A search that covers
such a run says its results are incomplete (`incomplete` and `partly_indexed`
with `--json`), and `--reindex` names these runs; only `--reindex --all` reads
them again.

Exit codes: `0` (success, even with no matches), `1` (FTS5 unavailable in
this Python's SQLite, or runtime error), `2` (usage error / empty query /
`--reindex` capsule directory missing or unlistable).

---

## Offline drift and tool-schema analysis (experimental, ADR-0147/0148)

Read-only, offline detectors over sealed capsule evidence. Each command loads a
JSON document from a path, prints a terminal report (or a machine-readable one
with `--json`), and never mutates any capsule. A flagged drift, silent failure,
or breaking schema change is a **detector observation to investigate, never a
verdict or gate** — the commands exit `0` whether or not anything is flagged,
and `2` only on missing or malformed input (a NaN or infinite sample, threshold or
quality signal is malformed: no value compares against it). This first slice takes the
samples/runs directly in the document; a collector that reads them from sealed
capsules over a `--baseline`/`--window` range is a documented follow-on.

### nova a2a-objects map (experimental, ADR-0149)

Map A2A `Task` / `Message` / `Artifact` objects onto capsule entities, recording a
field-by-field `mapping_manifest` and a `roundtrip_digest`.

```bash
nova a2a-objects map --objects objects.json --out facet.json
```

Options:
- `--objects` (required) — JSON: `{"tasks": [...], "messages": [...], "artifacts": [...]}`.
  Any other top-level key is refused, so a misspelled section is not silently skipped.
- `--out` — write the facet JSON here (default: print to stdout)

> **Message parts are bound, never stored.** A `parts` array can carry user
> content, so the mapping keeps only `parts_digest` (ADR-0009). A re-export
> therefore carries `parts_digest` in place of `parts` — a bounded reconstruction,
> not a fabricated one.
>
> **Nothing is dropped silently.** Any field of a source object that this mapping
> does not carry is listed in that object's `unmapped[]`, and the command reports
> the count.

Exit codes: `0` (mapped, or nothing to map), `2` (missing/malformed input).

---

### nova a2a-objects roundtrip (experimental, ADR-0149)

Re-export the mapped objects and assert they reproduce the `roundtrip_digest`.

```bash
nova a2a-objects roundtrip --facet facet.json
```

Options:
- `--facet` (required) — a facet JSON, or a capsule carrying one in `facets.a2a_objects`

Exit codes: `0` (round-trip reproduces the digest), `1` (**divergence** — the
diverging object and its fields are named on stderr), `2` (bad input, including a
document that carries no `a2a_objects` facet).

The digest is computed over the **re-exported** objects rather than over the stored
facet, so the check exercises map → store → export. A digest taken over storage
would be re-derived from the same bytes and match unconditionally.

---

### nova a2a-card capture (experimental, ADR-0149)

Record an A2A 1.0 Agent Card as portable capsule evidence. The **full** card is
stored, not a summary, so any A2A-aware tool can read the agent's identity out of
the evidence without knowing anything about NovaFabric's schema.

```bash
nova a2a-card capture --card card.json \
  --well-known-url https://acme.example/.well-known/agent.json \
  --outputs ./outputs --out facet.json
```

Options:
- `--card` (required) — the A2A Agent Card JSON document
- `--well-known-url` — where the card was served from
- `--a2a-version` — protocol version (default `1.0`)
- `--outputs` — write the standalone portable export into this directory
- `--out` — write the facet JSON here (default: print to stdout)

> **`signature_ok` is not asserted.** A2A 1.0 cards are JWS-signed and NovaFabric
> has no JWS verifier wired, so the facet records
> `signature_status: "unverified: no JWS verifier configured"` rather than a verdict
> nobody reached. `signed` is structural — it says a signature block is *present*,
> never that it is valid. Supply a verifier through the Python API
> (`a2a.card.build_facet(..., verifier=...)`) to get a real `signature_ok`.

A card nested more than 512 levels deep is refused as unreadable.

Exit codes: `0` (captured), `2` (missing or malformed card).

---

### nova a2a-card verify (experimental, ADR-0149)

Recompute the card fingerprint from a stored facet and report whether the card has
been altered since capture. Needs no key material and no network.

```bash
nova a2a-card verify --facet facet.json
```

Options:
- `--facet` (required) — a facet JSON, or a capsule carrying one in `facets.a2a_card`

Exit codes: `0` (fingerprint matches and no difference found in the signature block), `1` (**the card changed**, or its
signature block differs from the facet's `signed` or `signature_digest` fields), `2` (bad input). A signed facet with
no `signature_digest` has its block checked for presence only (`signature_block_matches: null`).

The signature is **not verified offline** (`signature_ok` is `null`, status `not re-verified offline`): nothing
here checks a JWS. What the facet stored at capture time is reported as `recorded_signature_ok` /
`recorded_signature_status`, a claim anyone can edit, never as the verdict. `card_fingerprint` excludes the
signature, so a facet also records `signature_digest` (SHA-256 of the signature block) and `signature_block_matches`
reports whether the stored block is still that one (`null` for a facet captured before the field existed). Releases
up to v0.107.0 echoed the stored `signature_ok` as the result.

The recorded fingerprint is never rewritten to the observed one — that would
redefine which card was presented and turn a detected alteration into a silently
accepted new identity.

---

### nova replay-equivalence regime (experimental, ADR-0144)

Report whether a run executed in a regime where a replay could be **expected** to
match — the context an equivalence verdict needs to mean anything.

```bash
nova replay-equivalence regime --capsule ./capsule
```

Options:
- `--capsule` (required) — capsule directory holding `model-calls.jsonl`

Exit codes: `0` (eligible), `1` (**not eligible, or unknown**), `2` (bad input).

> **Why this matters.** Divergence from a run taken at `temperature=1.2` tells you
> almost nothing; the same divergence from a fully pinned run is a finding.
> `schemas/replay-attestation.schema.json` already names the classes — `BIT_EXACT`,
> `BOUNDED_EQUIVALENT`, `NON_DETERMINISTIC`, the last for *"missing pins, unpinned
> seed/temperature"* — and this supplies the input they need.
>
> **`unknown` is not `eligible`, and exits `1`.** A run that recorded no
> temperature has not demonstrated a replay was expected to match. That is a
> statement about the evidence, not an accusation about the run.
>
> **The facts travel with the verdict.** `calls_without_temperature`,
> `calls_with_nonzero_temperature`, `calls_without_seed` and the observed
> `temperatures` are all reported, so a caller who accepts temperature-0 without a
> pinned seed can reach that conclusion from the record rather than being bound by
> the stricter default.

---

### nova replay-equivalence check (experimental, ADR-0144)

Emit the **behavioral-equivalence verdict** for two trajectories: were the tool
calls the replay made equivalent to the baseline's, under a declared match mode and
tolerance?

```bash
nova replay-equivalence check --baseline baseline.json --replay replay.json \
  --mode ordered --tolerance 0.0
```

Each trajectory is a JSON array of `{"name": "...", "arguments": {...}}` objects.

Options:
- `--baseline` / `--replay` (required) — the two trajectories
- `--mode` — correspondence required: `set` | `ordered` (default) | `edit`. In `edit` mode the distance is a Levenshtein edit distance over the calls, but `divergent_steps` are compared by position, so an inserted or removed call marks every later step divergent (one inserted call at the start of a 3-call run: distance `0.25`, four divergent steps). Aligning the steps to the edit script is future design.
- `--tolerance` — maximum distance still counted as equivalent (default `0.0`, exact); a finite number of at least 0. `nan`, `inf` or a negative value exits `2`
- `--rule` — canonicalization rule (repeatable)
- `--commutable` — a tool whose order does not matter (repeatable)
- `--idempotent` — a tool whose retries collapse (repeatable)

Exit codes: `0` (equivalent), `1` (**not equivalent**), `2` (bad input).

> **Why non-equivalence is a non-zero exit.** Unlike `nova drift`, whose detectors
> are observations and always exit `0`, non-equivalence is the condition a canary
> replay alarms on (ADR-0147 D3).
>
> The verdict records `rules_version` and `rules_applied`, because a verdict whose
> canonicalization is unknown cannot be re-derived later. Tolerated divergences are
> still listed — allowing slack does not hide what it allowed.
>
> **This is not `nova replay --check-equivalence`.** ADR-0147 writes the surface
> that way; `nova replay` performs a replay, and fusing the verdict into it needs
> integration with the replay engine's output. That remains future work. This is the
> verdict surface a scheduler calls.

---

### nova assure-impact report (experimental, ADR-0147)

Aggregate per-run **C3 equivalence verdicts** for a corpus of pinned baselines
replayed through a substituted model, into one report for `from_model` → `to_model`.

```bash
nova assure-impact report --corpus corpus.json --worst 5 --out report.json
```

The corpus is `{"from_model": "...", "to_model": "...", "runs": [...]}`, where each
run carries `baseline_id`, the C3 `equivalent` verdict, its `distance` (a finite
number in `[0, 1]`), and optionally `cost_before`/`cost_after` (integer minor
units + ISO-4217) and `tokens_before`/`tokens_after` (non-negative integers). A
value outside those ranges, or `NaN`, exits `2`.

Options:
- `--corpus` (required) — the corpus document
- `--worst` — how many regressions to list (default 5)
- `--out` — write the report JSON here

Exit codes: `0` (report produced — **including when runs regressed**), `2` (bad input).

> **It decides nothing.** ADR-0147 states NF-154 must not decide whether to adopt
> the new model, so there is no recommendation field and a regression is not a
> non-zero exit — exiting non-zero would be the adoption decision, made by an exit
> code.
>
> **Three things the report refuses to fudge.** A run with no cost data is not a run
> that cost zero, so each delta reports how many runs contributed and how many
> carried nothing. A corpus mixing currencies is refused rather than summed. And
> `equivalent + regressed + inconclusive == n` is enforced — a baseline that could
> not be replayed is *inconclusive*, never silently counted as a pass.

---

### nova assure-alarm check (experimental, ADR-0147)

The **standing production regression alarm**. Runs the shipped Wilson + Wald-SPRT
primitive over a window of run outcomes and emits `no-regression`, `regression` or
`inconclusive` — firing **only** on a statistically significant regression.

```bash
nova assure-alarm check --window window.json
```

The window document is `{"metric": "...", "baseline": [1,0,...], "window": [1,0,...]}`,
where each outcome is `1 = healthy` and both lists are **oldest first**. The test reads the
window **newest first** and stops at its first verdict: older outcomes are counted in the output
but not weighed, so late failures fire whatever came before them, and a failure burst followed
by enough healthy outcomes does not. An outcome that is not `0` or `1` (including a
nested list or object) exits `2`.

Options:
- `--window` (required) — the window document
- `--drift-flags` — outcomes are `1 = drifted` rather than `1 = healthy`; both sides are inverted
- `--p0` / `--p1` — SPRT null / alternative pass-rates

Exit codes: `0` (no regression, **or inconclusive**), `1` (**alarm fired**), `2` (bad input).

> **Why an SPRT and not a threshold.** Agentic pass@1 swings several points as noise
> even at temperature 0, so a bare delta gate fires on noise. A single-run dip does
> not fire here. `inconclusive` means "not enough evidence yet" and is **not** a
> regression — treating undecided as regression is the false alarm the SPRT exists
> to prevent.
>
> ⚠ **Polarity matters.** If your window is drift flags (`1 = drifted`) and you omit
> `--drift-flags`, the alarm inverts silently: it fires on improvement and stays
> quiet on a real regression, while every number in the output still looks plausible.
>
> **This is not the promote gate.** ADR-0147 D4 leaves ADR-0080 unchanged, so this
> never uses the gate's exit-code contract (`3` on regression). It exits `1` because
> an alarm exists to be noticed.

---

### nova assure-canary record (experimental, ADR-0147)

Record one **canary replay** of a pinned baseline: which baseline, when, which
stack, the C3 equivalence verdict, its drift score, and whether that alarms.

```bash
nova assure-canary record --run canary.json --out record.json
```

The run document is `{"baseline_id", "ran_at", "stack": {component: version},
"equivalent": bool, "drift_score": float, "baseline_stack": {...}}`. `drift_score`
is optional; when given it must be a finite C3 distance in `[0, 1]`, or the command
exits `2`.

Options:
- `--run` (required) — the run document
- `--out` — write the record JSON here

Exit codes: `0` (equivalent), `1` (**alarm — not equivalent**), `2` (bad input).

> ⚠ **This records a canary run; it does not schedule or perform one.** NF-153 also
> requires re-running each pinned baseline against the current stack on a declared
> cadence. That orchestration needs live infrastructure and is **not built** —
> ADR-0147's standing production loop still does not exist.
>
> **The stack fingerprint is the point.** It answers *"was this canary judged
> against the same stack as the baseline?"*, because a verdict compared across two
> different stacks is not a comparison, and a "regression" that is really a stack
> change is a false alarm that looks exactly like a true one. The command says so
> when the stack changed — and says so distinctly when the baseline's stack is
> **unknown**, which is not the same as matched.
>
> Equivalence is never scored here; the verdict comes from
> `nova replay-equivalence check`.

---

### nova assure-run record (experimental, ADR-0147)

Record that a scheduled continuous-assurance run executed — which baselines it
checked, which detectors ran, how many alarms fired, and when the next run is due.

```bash
nova assure-run record --schedule nightly --ran-at 2026-07-12T00:00:00Z \
  --cadence 86400 --baseline bl-support-agent-golden-2026Q2 \
  --detector output-drift --alarms 1 --out attestation.json
```

Options:
- `--schedule` (required) — identifier of the assurance schedule
- `--ran-at` (required) — RFC 3339 timestamp of the run (a UTC offset is required)
- `--cadence` (required) — expected seconds between runs; must be positive
- `--baseline` — a `baseline_id` this run checked (repeatable)
- `--detector` — a detector that ran (repeatable)
- `--alarms` — how many alarms fired (default `0`)
- `--out` — write the attestation JSON here

> `next_due` is **derived** from `--ran-at` plus `--cadence` and cannot be supplied.
> It is the mechanism by which a missed run is detected, so a caller-chosen value
> could promise a due date that never arrives.

Exit codes: `0` (recorded), `2` (bad timestamp, non-positive cadence, empty schedule id,
or a `next_due` past the representable date range, year 9999).

---

### nova assure-run check (experimental, ADR-0147)

Report whether the next assurance run is overdue.

```bash
nova assure-run check --attestation attestation.json --now 2026-07-15T00:00:00Z
```

Options:
- `--attestation` (required) — attestation JSON, or a capsule carrying one
- `--now` (required) — the RFC 3339 instant to judge against

Exit codes: `0` (on time), `1` (**overdue**), `2` (bad input, including a stored
cadence or timestamp outside the representable date range).

> **How a run that never happened is detected.** A missed run writes nothing, so
> there is no record of it to inspect. The verdict is computed against the
> *previous* attestation's `next_due` — the artifact that proves the failure is the
> last success. Exactly-due is not yet overdue.

---

### nova assure-baseline pin (experimental, ADR-0147)

Designate a sealed capsule as a **golden baseline** — the fixed reference every
drift detector measures against. The pin binds the run to its capsule Merkle
root, so it names specific bytes rather than a run id that could later point at
different content.

A pin is **immutable**: it is never edited, and a new pin supersedes it. That is
what keeps a comparison made last quarter reproducible after the baseline moves on.

```bash
nova assure-baseline pin --capsule ./capsule --run run-8f2a \
  --id bl-support-agent-golden-2026Q2 --criterion goal \
  --pinned-at 2026-07-01T00:00:00Z --out pin.json
```

Options:
- `--capsule` (required) — directory of the sealed golden capsule
- `--run` (required) — run id of that capsule
- `--id` (required) — identifier for this baseline
- `--criterion` (required) — which axis this is a baseline for: `goal` | `trajectory` | `output-dist` | `cost`
- `--pinned-at` (required) — RFC 3339 timestamp with a UTC offset (`Z` or `±HH:MM`); a bare date or a naive time is refused. The value is stored exactly as given.
- `--out` — write the pin as JSON to this path (default: print to stdout)

Exit codes: `0` (pinned), `2` (missing capsule, unknown criterion, a `--pinned-at` that is not an RFC 3339 timestamp, or malformed input).

---

### nova assure-baseline verify (experimental, ADR-0147)

Recompute a pinned capsule's sealed root offline and report whether the pinned
bytes are still the bytes on disk. **The pin is never rewritten** — not even on a
mismatch. Updating it to match what was found would "repair" the record by
redefining the object, turning detected corruption into a silently accepted new
baseline.

```bash
nova assure-baseline verify --pin pin.json --capsule ./capsule --run run-8f2a
```

Options:
- `--pin` (required) — a baseline pin JSON, or a capsule carrying one in `facets.baseline`
- `--capsule` (required) — directory of the capsule to re-hash
- `--run` (required) — which pinned run that capsule corresponds to

Exit codes: `0` (roots match), `1` (**mismatch** — the pinned bytes changed), `2` (bad input, the run is not in this pin, or the pin names the run more than once with different roots — an ambiguous pin, so nothing is verified). `pin` refuses to build a pin that names a run twice.

> **Not in this slice:** `nova assure-baseline list`. Listing pins across a fleet
> needs a global pin registry, which is a storage decision of its own. The pin
> lives in `facets.baseline` on the capsule, as ADR-0147 §4.1 specifies.

---

### nova drift collect (experimental, ADR-0147)

Read sealed capsules into the document a drift detector consumes. Until this
existed, every `nova drift` subcommand took a hand-written document.

It reads through the same ADR-0129 scanner `nova query` uses — one definition of
what a capsule is, one meaning for a window (`since` inclusive, `until`
exclusive) — with the ADR-0225 row cache in front of it.

Unlike `nova query`, the window-based outputs (`--emit runs`, `detect`, `silent-failure`) do not
skip a capsule that cannot be indexed: they exit `2` and give the reason. `--emit fingerprint`
reads only the runs you name, so an unreadable manifest elsewhere in the store does not stop it.

```bash
nova drift collect --capsules ./capsules --window 7d.. --json
nova drift collect --capsules ./capsules --window 7d.. --emit silent-failure \
  --quality-metric pass-rate --threshold 0.8 --json > runs.json
nova drift collect --capsules ./capsules --emit detect --dimension cost \
  --baseline 30d..2026-07-05T00:00:00Z --window 2026-07-05T00:00:00Z.. \
  --statistic psi --threshold 0.2 --json > drift.json
nova drift collect --capsules ./capsules --emit fingerprint \
  --run run-42 --baseline-run golden-1 --threshold 0.2 --json > fp.json
nova drift collect --emit root-cause --run run-42 --baseline-run golden-1 --json > rc.json
```

Options:
- `--capsules PATH` (required) — directory of sealed Run Capsules
- `--window SINCE..UNTIL` (required) — the window being examined; either side may be empty. `SINCE` accepts a duration (`7d`) or a timestamp
- `--emit runs|detect|silent-failure|fingerprint|root-cause` — default `runs`, the neutral per-run record list
- `--baseline SINCE..UNTIL` — the comparison window (`--emit detect`)
- `--dimension D` — `cost`, `prompt-tokens`, `completion-tokens`, `total-tokens`, `latency`, `model-calls`, or `score:<name>`. The record `kind` is **derived** from it: `score:*` is output-drift, the rest is behavioral-drift
- `--statistic psi|ks` — the two-sample statistic (`--emit detect`)
- `--threshold FLOAT` — your policy; **never defaulted**
- `--quality-metric NAME` — the score to read (`--emit silent-failure`; **opt-in** for `--emit fingerprint`, where folding scores in unasked would change the basis and the signature)
- `--run ID` / `--baseline-run ID` — the run to fingerprint and the one to compare it against (`--emit fingerprint`, which is keyed by run id rather than by the window)
- `--commutable NAME` / `--idempotent NAME` — repeatable; passed through to the C3 canonicalizer
- `--kind KIND` — provenance kind to compare; repeatable (`--emit root-cause`)
- `--depth N` — lineage walk depth, default `5`; recorded in the document because a walk too shallow to reach the change looks exactly like no change (`--emit root-cause`)
- `--lineage-db PATH` — lineage store to read; the default store when omitted (`--emit root-cause`)
- `--baseline-id ID` — optional pinned-baseline id to record
- `--no-cache` — authoritative full scan, ignoring the ADR-0225 row cache
- `--json` — emit the document (the form the detectors read)

It **collects; it does not judge** — no `drifted` flag is computed here. A run
that recorded no value is left out of a sample and counted as `missing`, never
entered as a zero; mixed currencies are refused rather than summed; and an empty
sample refuses to become a drift document, because a statistic over nothing is
no evidence rather than evidence of no drift.

`--emit root-cause` reads the lineage store rather than the capsule tree, so it
needs no `--capsules`. A run **absent from the lineage graph is refused**: an empty
ancestor list on both sides diffs to `no_change`, which would report "nothing
changed" from missing data.

Exit codes: `0` (document rendered), `2` (bad input, unknown dimension, missing policy flag, an empty sample, or a capsule whose manifest or `tool-calls.jsonl` cannot be read; a linked `tool-calls.jsonl` is refused, never followed).

---

### nova drift detect (experimental, ADR-0147)

Compute an offline two-sample drift record from supplied samples — no model
re-invocation, zero token cost.

```bash
nova drift detect drift.json
nova drift detect drift.json --json
```

Options:
- `<document>` (positional, required) — JSON: `{kind: output|behavioral, ...samples..., threshold}`. `output` documents carry `{metric, statistic, baseline[], window[], window_meta, baseline_id?}`; `behavioral` documents carry `{dimension, distance, baseline, window}`
- `--json` — emit the drift record as JSON

Exit codes: `0` (record rendered, drifted or not), `2` (missing or malformed input).

---

### nova drift silent-failure (experimental, ADR-0147)

Flag runs that reported success but whose quality signal fell below a
threshold. A silent failure is surfaced for review — it is a detector
observation, not a determination that the run failed.

```bash
nova drift silent-failure runs.json
nova drift silent-failure runs.json --json
```

Options:
- `<document>` (positional, required) — JSON: `{runs: [{run_id, status, quality_signal}], threshold, success_statuses?}`
- `--json` — emit the silent-failure report as JSON

Exit codes: `0` (report rendered, whether or not any run is flagged), `2` (bad input).

---

### nova drift root-cause (experimental, ADR-0147)

Link an observed drift to the input(s) that changed between a baseline and a
drifted run. Diffs the two runs' lineage provenance ancestors down to the
model/prompt/tool/dataset that changed. The result is a **correlation, not a
cause** — a hypothesis to investigate.

```bash
nova drift root-cause rc.json
nova drift root-cause rc.json --json
```

Options:
- `<document>` (positional, required) — JSON: `{baseline: [{kind, ref}], drifted: [{kind, ref}], kinds?}`
- `--json` — emit the root-cause hypothesis as JSON

Exit codes: `0` (rendered, whether or not anything changed), `2` (bad input).

---

### nova drift fingerprint (experimental, ADR-0147)

Compute a run's **behavioral fingerprint** — a deterministic, offline-reproducible
signature over its C3-canonicalized trajectory, tool mix and score profile — and,
when a baseline is supplied, the distance to it.

Because the trajectory is canonicalized by the same ADR-0144 canonicalizer the
equivalence engine uses, a collapsed idempotent retry or a reordered pair of
*declared-commutable* calls does **not** move the signature, while a different
trajectory does. The distance is computed from the basis components, never from the
signatures — a digest can only answer same/different.

```bash
nova drift fingerprint run.json
nova drift fingerprint run.json --json
```

Options:
- `<document>` (positional, required) — JSON: `{run: {run_id, calls: [{name, arguments}], scores?}, baseline?: {…same shape…}, threshold?, commutable?: [], idempotent?: []}`. Scores are higher-is-better in `[0, 1]`; an out-of-range score is refused rather than clamped. `threshold` is required whenever `baseline` is present.
- `--json` — emit the fingerprint (or the comparison) as JSON

A comparison whose two fingerprints share no basis component reports `distance: null`
and `shifted: null` with a stated reason — *unknown* is not *unchanged*. Comparing
fingerprints built under different canonicalization rule versions is refused rather
than scored.

`shifted` is `distance >= threshold`, the rule `nova drift detect` uses for `drifted` (ADR-0147): a distance exactly at the
threshold is the alarm in both. Releases up to v0.107.0 used `>` here.

Exit codes: `0` (rendered, shifted or not — it is an observation, not a gate), `2` (bad input).

---

### nova capture-ui (experimental, ADR-0148 D3)

Read the GUI actions a computer-use agent took and the screens it saw (NF-166/167).

```bash
nova capture-ui show   --capsule ./capsules/run-42
nova capture-ui show   --capsule ./capsules/run-42 --json
nova capture-ui verify --capsule ./capsules/run-42
nova capture-ui verify --capsule ./capsules/run-42 --strict
```

Subcommands:
- `show` — the recorded `ui_actions` and `ui_observations`
- `verify` — check that stored observation bytes still hash to their `content_hash`.
  A `blob_ref` is read only inside the capsule, never through a link, a FIFO or a device,
  and never above `NOVAFABRIC_MEDIA_MAX_BYTES`; an absolute or `..` reference, or any of
  those, is reported unresolved and is not read

A facet that is in the capsule but malformed (a field missing, wrong or extra) is never
read as absent. `verify` exits 2 for it, with or without `--strict`. `show` names it on
stderr (in `errors` under `--json`), still shows the other facet, and exits 0. Error
messages name the field, never its value.

Options: `--capsule PATH` (required) · `--json` · `--strict` (`verify` only)

⚠ **A digest of typed text is not a redaction — read this before enabling GUI capture.**
Keystrokes are the highest-PII-risk content NovaFabric touches, and what people type into
GUIs is exactly the low-entropy material a dictionary defeats: passwords, PINs, coupon
codes, postcodes, names, dates of birth. A plain `sha256` of that is a *verifiable oracle* —
anyone holding the capsule confirms a guess by hashing candidates. Three layers apply:

1. **Scanned before it is digested.** Typed text goes through the ADR-0009 rule pack first.
   On a match **no digest is written at all** — the action records `redacted: true` with a
   `redaction_reason` naming the rule. A digest *of a detected secret* is strictly worse
   than an absence.
2. **Salted per capsule.** What survives is digested under a random salt recorded once in
   the facet. "Was the same string typed twice in this run?" stays answerable — the only
   thing the field is for — while precomputed tables and cross-capsule correlation stop
   working.
3. **The residual is stated, not hidden.** A salted digest **does not** stop someone holding
   the capsule from brute-forcing a short input: the salt is right beside it. `show` prints
   that caveat whenever it prints a digest.

Raw typed text is stored **only** when byte capture is opted in (`NOVAFABRIC_CAPTURE_MEDIA=1`,
ADR-0125) *and* the text survives the redaction pass. Opting in is not opting out of the
secret rules. The variable is read once, when a run starts.

**Observations are ADR-0125 MediaParts, not a second blob store.** Screenshots and DOM
snapshots carry `content_hash` and `byte_size` always, `blob_ref` only under the same opt-in.
An observation with no `blob_ref` is **not** an integrity failure in `verify` —
reference-metadata-only is the default, and counting it as unresolved would make every
privacy-preserving capsule look corrupt.

**Fail-open is a safety property (ADR-0148 I-3).** NovaFabric sits beside an agent driving a
real browser. A capture hook that raises must not stop the agent's click, so nothing here
propagates an exception — a lost action increments `dropped`, which travels with the facet
so a short list never reads as a complete one.

⚠ **NovaFabric never performs a GUI action.** It records that one was declared. Driving or
replaying a browser is acting, not recording, and ADR-0148 rejects it as scope.

Exit codes: `0` (shown, or verified — **including a verify that finds a tampered
observation**, because reporting one is the job succeeding), `1` (`verify --strict` with any
unresolved observation), `2` (bad input).

---

### nova provenance (experimental, ADR-0148 D1)

Bind a C2PA / Content-Credentials manifest to the exact `content_hash` of a captured
media part, and read back the recorded watermark-presence *claims*.

```bash
nova provenance bind --capsule ./capsules/run-42
nova provenance bind --capsule ./capsules/run-42 --write
nova provenance bind --capsule ./capsules/run-42 \
  --manifest ./aa11….c2pa.json --write
nova provenance bind --capsule ./capsules/run-42 --output-hash sha256:aa11… \
  --producing-model img-gen-v3 --producing-run-id run_42 \
  --art50-marking-claimed --nf094-receipt-digest sha256:ee55… --write
nova provenance show    --capsule ./capsules/run-42 --json
nova provenance verify  --capsule ./capsules/run-42
nova provenance verify  --capsule ./capsules/run-42 --strict
nova provenance output  --capsule ./capsules/run-42
nova provenance watermark show --capsule ./capsules/run-42 --bind --write
```

Subcommands:
- `bind` — discover manifests and bind them to media hashes (NF-161/163). Writes nothing
  without `--write`
- `show` — print the `media_provenance` facet a capsule already carries
- `verify` — per-entry `active_manifest_ok` / `hard_binding_ok` / `cert_chain_ok`, compared
  again from the capsule (the stored verdict is not repeated). An entry whose media or manifest
  is missing or changed is not established; pass `--manifest` again for a manifest that was
  bound from outside the capsule
- `output` — the NF-163 per-artifact output receipts and their NF-094 cross-link
- `watermark show` — the NF-162 presence claims; `--bind` reads them from the manifests

Key options:
- `--capsule PATH` (required) — one Run Capsule directory
- `--manifest PATH` — an explicit manifest named `<sha256-hex>.c2pa.json`, repeatable.
  Overrides sidecar discovery. **The filename is the binding**: a manifest named for other
  content will not attach to whatever media the capsule happens to hold
- `--output-hash HASH` — `content_hash` of media the agent *produced*, repeatable (NF-163)
- `--producing-model` / `--producing-run-id` / `--art50-marking-claimed` /
  `--nf094-receipt-digest` — the NF-163 fields carried on output entries only
- `--capture-manifests` — record that manifest bytes were retained (ADR-0125 opt-in)
- `--write` — persist the facet into `capsule.yaml`, atomically. A symlinked `capsule.yaml` is refused (exit 1), and so is a sealed capsule unless `--force-unseal` is also given (the seal then no longer matches, and a warning says so). `nova provenance watermark show --bind --write` behaves the same. Releases up to v0.107.0 wrote through a link and broke a seal silently.
- `--force-unseal` — with `--write`, write into a sealed capsule anyway
- `--strict` (`verify` only) — exit `1` when any binding is not established
- `--json` — emit as JSON, including on the empty path

**`cert_chain_ok` is always `unknown`, and never inferred from a signature.** The signer's
public identity *is* read out of the manifest, but verifying an X.509 chain needs a trust
store and a chain verifier, and NovaFabric ships neither offline and adds no dependency for
one. The field therefore stays `null` and carries the machine-readable reason
`no_offline_cert_chain_verifier`. A fabricated `true` would put a verification that never
happened into signed evidence.

**A binding checked against stored bytes is stronger than one checked against a recorded
field.** Byte capture is opt-in (ADR-0125 D2), so most capsules hold a `content_hash` and no
blob. Both comparisons are worth making, but they are not the same evidence, so every entry
records which one was used in `bound_against` (`blob_bytes` or `recorded_hash`). Only the
first can detect a blob whose bytes no longer match what was recorded.

**Absent is not false.** Media with no manifest produces **no entry** — never one with
`hard_binding_ok: false`. A manifest declaring no hard binding yields `null`, not `false`.
And a watermark `present` has three values: `true`, `false` (somebody looked and said no),
and `unknown` (**no claim exists**). `unknown` never renders or serialises as `false`.

**Watermark presence is pattern-only.** NovaFabric records a claim carried by C2PA
soft-binding, a declared assertion, or a third-party detector's result handed to it as data.
It never imports, ships, or depends at runtime on a proprietary detector (SynthID, Luna) —
enforced by a test that imports the package in a fresh interpreter and asserts none is
loaded.

⚠ **Manifests are discovered as JSON sidecars** at `outputs/<sha256-hex>.c2pa.json`, or
passed with `--manifest`. A sidecar that does not parse (including JSON nested deeper than
the decoder allows) is skipped; the others still bind. Extracting an **embedded** JUMBF manifest from image bytes is
**not implemented** and would need a C2PA library; a capsule whose media carries only
embedded manifests yields no entries. `media_parts_scanned` and `manifests_found` travel
with every answer so that reads as "nothing was found", not "nothing was there".

Fail-open (ADR-0148 I-3): a capsule with no manifests produces no facet and exits `0`.

Exit codes: `0` (bound, shown, or verified — **including a verify that found a broken
binding**, because reporting one is the job succeeding), `1` (`verify --strict` with any
binding not established), `2` (bad input).

---

### nova toolschema conformance (experimental, ADR-0148)

Seal a capsule's recorded ADR-0128 conformance verdicts so they are **tamper-evident**,
or compare their digest with one you already hold.

```bash
nova toolschema conformance --capsule ./capsules/run-42 --json
nova toolschema conformance --capsule ./capsules/run-42 --predicate --json
nova toolschema conformance --capsule ./capsules/run-42 --verify sha256:49fd32…
```

Options:
- `--capsule PATH` (required) — one sealed Run Capsule directory
- `--predicate` — emit the in-toto predicate fragment (the **digest and counts only**) for
  `capsule_statement(extra_predicate=...)`
- `--verify DIGEST` — recompute the digest from the recorded verdicts and compare it with
  `DIGEST` (case and surrounding whitespace are ignored; the `sha256:` prefix is
  required). Only the digest is compared: no signature or attestation is read or checked, so
  take `DIGEST` from a source you trust. With `--json` the result is
  `{"verified": …, "checked": "digest", "recomputed": …}`
- `--json` — emit as JSON

**The verdicts and the digest live apart on purpose.** The verdicts belong in the capsule
facet; the digest goes into the signed attestation. That is what leaves `--verify` two
independent sources to compare — a check that recomputed from the object carrying the
digest would re-hash its own input and could never fail.

**A call that declared no schema is `unchecked`, never conforming.** Otherwise a capsule
where nothing declared a schema would report perfect conformance having validated nothing.
So is a call whose verdict is `null` for every target — the declared schema could not be
resolved, or only a result schema was declared and the tool errored: nothing was validated.

⚠ An ADR-0128 verdict carries `checked_at`, so re-running validation yields a different
verdict and therefore a different digest. The seal covers *this record*, not the act of
validating; a re-derived digest differing from the sealed one is not a seal failure.

Exit codes: `0` (sealed, whatever the counts — it records, it does not gate; or verified),
`1` (**`--verify` mismatch** — a broken seal is a finding), `2` (bad input, or a capsule with
no tool calls, since a digest over an empty list is a constant).

---

### nova toolschema deprecations (experimental, ADR-0148)

Flag every sealed run still pinned to a retired tool version.

```bash
nova toolschema deprecations --capsules ./capsules --tool mcp://acme/search \
  --version 1.0.0 --deprecated-at 2026-07-28 --successor mcp://acme/search@2
```

Options:
- `--capsules PATH` (required) — directory of sealed Run Capsules to scan
- `--tool ID` (required) — the tool whose version is retired
- `--version V` (required) — the retired version
- `--deprecated-at DATE` (required) — ISO-8601; an unparseable date is refused rather than stored
- `--successor ID` — replacement tool, when one was declared. Absent stays **absent** — never `""`
- `--json` — emit the `tool_deprecation` record as JSON

**Three buckets, not two.** `tool_version` is a required field of the ADR-0128 tool-call
schema, documented as *"Semver if known; `unknown` otherwise"*. A run recorded as
`unknown` can be neither confirmed as pinned nor cleared, so it is reported in its own
`unknown_version_run_ids` list rather than folded into either answer. So is a run whose
call to the tool has a blank version or none at all — a replay placeholder record
(ADR-0321) need not carry one. Deprecating the literal version `unknown` is refused, since
it would flag every run whose version the capture path could not determine.

`capsules_scanned` travels with the result: without it, "no run is affected" and "no
capsule was searched" serialise identically.

⚠ **Scope.** The dependent set is read from each capsule's `tool-calls.jsonl`, not from
the lineage graph — `lineage/_writer.py` emits `run`, `asset` and `artifact` nodes only,
so there are no tool nodes to reference. Emitting them is a documented follow-on.

It **reports; it does not gate** — exit `0` whether or not any run is pinned, `2` only on bad input
(including a capsule whose manifest or call records cannot be read: the scan stops rather
than report a list that skipped it).

---

### nova toolschema track (experimental, ADR-0148)

Classify a tool-schema change between two versions: `additive`, `breaking`,
`deprecation`, or `unknown`.

```bash
nova toolschema track --tool mcp://acme/search --from-schema v1.json --to-schema v2.json
nova toolschema track --tool mcp://acme/search --from-schema v1.json \
  --to-schema v2.json --json
```

Options:
- `--tool ID` (required) — stable tool identity, e.g. `mcp://acme/search`
- `--from-schema PATH` / `--to-schema PATH` (required) — the two JSON Schemas
- `--max-diff N` — bound on the recorded diff, default `100`. The **class is computed over the full comparison**, so truncating the evidence never softens the verdict; `diff_truncated` and `diff_total` say the list is partial
- `--json` — emit the `tool_schema_change` record as JSON

It follows the **additive-safe rule**: a new *optional* property is `additive`, while a
removal, a type change, an optional-to-required tightening, or a **new required**
property is `breaking` — that last one is an addition that breaks every payload ever
recorded. A schema built from `allOf`/`anyOf`/`oneOf`/`not`/`$ref` is not traversed and
is reported as `unknown` **with a reason**, because calling an unanalysed schema
`additive` would read as "safe to ship". The same goes for a change to any keyword it does
not compare — `items`, `enum`, `const`, `additionalProperties`, `pattern`, `format`, a
bound such as `maximum`, or a boolean schema. Only `title`, `description`, `examples` and
`$comment` may change without affecting the class. A type change at the root and a name
newly listed in `required` without a property schema are `breaking`.

Digests are over **canonical content**, not file bytes, so reformatting a schema is not
a change. (`nova toolschema impact` hashes the file itself — it identifies *which file
was checked*, a different question.)

It **classifies; it does not gate** — `breaking` is a fact about two schemas, not a
decision about shipping one. Pair it with `nova toolschema impact` to see which past
runs the change would actually break.

Exit codes: `0` (record rendered, whatever the class), `2` (missing/malformed schema, or a schema that is not a JSON object).

---

### nova toolschema impact (experimental, ADR-0148)

Report which historical runs break under a new tool schema: validates each
recorded tool call's arguments against the proposed JSON Schema using the
shipped ADR-0128 validator — it does not reimplement validation.

```bash
nova toolschema impact calls.json --new-schema new.json
nova toolschema impact calls.json --new-schema new.json --json
```

Options:
- `<document>` (positional, required) — JSON: `{tool_id, tool_calls: [{run_id, arguments}]}`
- `--new-schema PATH` (required) — the new JSON Schema to test past runs against
- `--json` — emit the `schema_impact` report as JSON

A run whose arguments reach a `$ref` the new schema cannot resolve has no verdict: it is
listed as could-not-be-checked (`unresolved_run_ids` in `--json`) and not counted in
`checked`. A `tool_calls` entry that is not a JSON object is refused (exit `2`, naming its
index), not skipped.

Exit codes: `0` (report rendered), `2` (missing or malformed input, or a new schema that
does not load as JSON Schema).

---

## Lineage commands (v0.4)

### nova lineage provenance

```
nova lineage provenance <ref> [--depth N] [--kind run|asset|artifact] [--edge-type TYPES] [--with-facets] [--output text|json]
```

Show what the given node depends on (forward traversal).

Options:
- `--edge-type TYPES` — walk only edges of these types (comma-separated). A node is listed only if a path of
  those edge types reaches it, so `spawned,delegated_to` follows a spawn and then a delegation. Valid values
  are every edge type the lineage store holds: the edges `nova capture` writes — `consumed` (run → asset),
  `produced_by` (artifact → run), `replayed_from` — plus `attested_by`, `depends_on`, `derived_from`,
  `evaluated_by`, `migration_source` (written by `nova migrate`), and the typed vocabulary `contains`, `spawned`, `delegated_to`, `member_of_session`,
  `wrote_memory`, `read_memory`. Omit for all edge types; an unknown type exits 1 and lists the valid ones.
  (Fixed 2026-10-22: before this, any `--edge-type` returned an empty result; and `consumed`/`produced_by`
  were rejected as unknown although capture writes them.)
- `<ref>` — a run id, an artifact ref, or an asset ref. Asset nodes are stored as `<registry>:<name>@<version>`;
  a bare `name@version` resolves to `local:name@version`. An unknown bare asset ref exits 1 and names the
  `local:` form it tried.
- `--with-facets` — print column-level lineage facets carried by traversed edges (experimental, ADR-0090): table, column names (never values), read/write access, extraction confidence. Also available on `blast-radius`.

```bash
nova lineage provenance my-agent --edge-type spawned,delegated_to
nova lineage provenance 01HX... --with-facets
```

### nova lineage blast-radius

```
nova lineage blast-radius <ref> [--depth N] [--kind run|asset|artifact] [--edge-type TYPES] [--with-facets] [--output text|json]
```

Show what depends on the given node (backward traversal).

Options:
- `--edge-type TYPES` — walk only edges of these types (comma-separated). Same semantics and valid values as `provenance`. Invalid types exit 1.
- `--with-facets` — print column-level lineage facets on traversed edges, as for `provenance` (experimental, ADR-0090).

```bash
nova lineage blast-radius my-model@v1.0 --edge-type consumed   # runs that consumed this asset version
nova lineage blast-radius my-model --edge-type contains,replayed_from
```

### nova lineage replay-chain

```
nova lineage replay-chain <run-id> [--output text|json]
```

Show the replay chain back to the original captured run.

### nova lineage time-travel

```
nova lineage time-travel <ref> --asof <iso8601> [--kind run|asset|artifact] [--output text|json]
```

Show the lineage state of a node as of a given timestamp.

### nova lineage import

```
nova lineage import <path>
```

(Re-)index lineage from a capsule directory or a parent runs/ directory. A capsule whose
`lineage.jsonl` is invalid, or whose edges are already indexed under another capsule, is reported
as skipped, the others are still indexed, and the command exits `1`. A capsule with no
`lineage.jsonl` is skipped without failing.

### nova lineage metrics

**Experimental (ADR-0212).**

```bash
nova lineage metrics [--top N] [--output text|json]
```

Rank structurally critical nodes over the whole local lineage graph: degree, PageRank
(bounded power iteration), betweenness (seeded sampling above 2 000 nodes — the output
says when it sampled), and articulation points ("single points of failure"). Scores are
descriptive rankings for attention, not calibrated importance. Oversize graphs fail
loudly at the whole-graph read bound instead of silently truncating.

### nova lineage root-cause

**Experimental (ADR-0213).**

```bash
nova lineage root-cause <run-id> [--depth N] [--capsule-dir DIR] [--output text|json]
```

Walk the failed run's upstream provenance and rank suspect nodes with bounded additive
signals: error evidence (cues shared with ADR-0084), recency decay, an edge-confidence
multiplier, and failure correlation across sibling failed runs. With `--capsule-dir`,
the responsible run is additionally step-attributed via the `nova diagnose` engine. No
error signal upstream → `responsible: null`; the command never fabricates a culprit.
Recency reads node and edge timestamps as ISO 8601; a timestamp without an offset is
taken as UTC.

### nova lineage export-graph

**Experimental (ADR-0214).**

```bash
nova lineage export-graph [--format graphml|gexf|cypher] [-o FILE] [--ref R [--kind K] [--depth N]]
```

Byte-stable export of the lineage graph (whole graph, or one node's provenance +
blast-radius neighbourhood via `--ref`) for enterprise graph tooling: GraphML/GEXF for
Gephi/yEd, idempotent Cypher `MERGE` statements for Neo4j. Topology and attributes
only — seal/signature material never travels with this export; nested edge facets are
carried as a `facets_json` string attribute.

### nova insights

**Experimental (ADR-0215).**

```bash
nova insights [--top N] [--output table|json|markdown] [-o FILE] [--cost-db PATH]
```

One synthesized report over the captured lineage graph: top hubs and articulation
points (ADR-0212), seeded Louvain communities, orphan nodes, health ratios
(largest-component fraction, orphan ratio), and best-effort cost hotspots (lineage
node payloads, or a `--cost-db` evidence-fabric DuckDB aggregate). Unavailable data
sources are reported as unavailable, never fabricated. A payload cost counts only when it
is a finite number (`NaN`, infinities and out-of-range integers are skipped).
`--output markdown -o FILE` produces a shareable weekly artifact.

### nova lineage emit-openlineage

```
nova lineage emit-openlineage <path> [--output TARGET] [--with-facets] [--otel-correlation]
```

Emit capsule runs as OpenLineage 2.0.2 events.

- `<path>` — a single capsule directory or a parent `runs/` directory (all capsules inside are emitted)
- `--output, -o TARGET` — destination: `-` for stdout, an `http://...` URL, or a file path
- `--with-facets` — **(NF-036, [ADR-0096](./decisions.md))** attach NovaFabric custom run facets to the COMPLETE event: `novafabric_capsule` (capsule id/run id/hash), `novafabric_eval` (verdict `passed`/`failed`/`n/a` + suite + metrics; an `eval_result.json` that is unreadable, not a JSON object, or not a regular file gives `n/a`, and a non-string `suite_id` or non-list `metrics` is omitted), `novafabric_policy` (promotion gate + decision), and the standard `executionParameters` facet (reproducibility run params). Additive — a consumer that ignores custom facets sees unchanged core OL events. Every facet is schema-validated before emission.
- `--otel-correlation` — also attach the `novafabric_otel_correlation` facet (`trace_id`/`span_id`) when the capsule records them, so a lineage node links to its OTel GenAI spans (NF-037). Implies `--with-facets`.

If `--output` is omitted, the target is resolved from `OPENLINEAGE_URL` → `OPENLINEAGE_FILE` → stdout.

```bash
# Stdout
nova lineage emit-openlineage ~/.novafabric/capsules/01HX.../  --output -

# HTTP endpoint (Marquez, Atlan, etc.)
nova lineage emit-openlineage ~/.novafabric/capsules/ --output http://marquez:5000

# With NovaFabric custom facets + OTel correlation
nova lineage emit-openlineage ~/.novafabric/capsules/01HX.../ --with-facets --otel-correlation

# Environment variable
OPENLINEAGE_URL=http://marquez:5000 nova lineage emit-openlineage ~/.novafabric/capsules/
```

**Dashboard equivalent:** Lineage tab → Export OpenLineage Events panel (returns JSON preview + copy button).

---

### nova lineage consume (experimental, cluster-scale)

```
nova lineage consume [--nats-url URL] [--kuzu-path DIR] [--subject SUBJECT]
                      [--batch-size N] [--fetch-timeout S]
                      [--flush-batch-size N] [--flush-interval-s S]
```

Runs the `LineageConsumer` NATS JetStream pull consumer (cap-006) in the
foreground: pulls capsule events, derives lineage edges, and bulk-COPYs them
into KuzuDB on a size-or-time flush trigger. Runs until interrupted (Ctrl-C).
This is the cluster-scale deployment path — local-mode capture never requires
this command; lineage is written directly by the local `SqliteLineageStore`.

Requires the `scale` extra (nats-py) and the `scale-kg` extra (kuzu):
`pip install 'novafabric[scale,scale-kg]'`.

- `--nats-url` — defaults to `$NOVA_NATS_URL`
- `--kuzu-path` — defaults to `$NOVA_KUZU_PATH` or `.nova/kg/lineage.kuzu`
- `--subject` — NATS subject pattern (default `novafabric.lineage.>`)
- `--batch-size` — max messages pulled per NATS fetch (default 500)
- `--fetch-timeout` — seconds per NATS fetch (default 1.0)
- `--flush-batch-size` — edges accumulated before a KuzuDB COPY flush (default
  2,000 — measured by the maintainers (benchmark not published): the 10K-edges/second
  write-throughput gate passes at this batch size and above, and falls short
  below it)
- `--flush-interval-s` — max seconds between flushes even below
  `--flush-batch-size` (default 15.0)

```bash
nova lineage consume
nova lineage consume --nats-url nats://127.0.0.1:4222 \
  --kuzu-path /var/lib/novafabric/lineage.kuzu
nova lineage consume --flush-batch-size 5000 --flush-interval-s 30
```

**At-least-once, not exactly-once:** a NATS message whose event yields an edge is
acked only after the flush that writes the edge to KuzuDB. A failed flush is
logged, acks nothing and leaves the messages for redelivery after `ack_wait`;
so are the unflushed messages of a stopped consumer. A crash between the write
and the ack writes an edge twice. A consumer this command creates allows twice
`--flush-batch-size` unacked messages (at least 1,000). A durable consumer that
already exists keeps its own `max_ack_pending`, and the command flushes when it
is reached, so batches can be smaller than `--flush-batch-size`.

**Producer taxonomy gap — resolved 2026-07-30 ([ADR-0220](./decisions.md)):**
the real event producer is `capture/orchestrator.py` (forwarded verbatim by
the Go `novafabric-spool-forwarder`, which never inspects `event_type`
itself — the earlier framing of this as a Go-vs-Python taxonomy problem was
itself found to be wrong during the fix). It now emits the canonical
`RunStarted`/`RunCompleted`/`RunFailed` event types with `parent_run_id`
populated, so this command correctly derives `SPAWNED_BY` edges from real
captured runs — verified end-to-end by
`tests/scale_architecture/test_lineage_consumer.py::TestRealProducerEndToEnd`.
**Remaining gap:** `ArtifactProduced`/`ArtifactConsumed` edges still require
a producer that emits those event types, which none currently does — only
run-boundary lineage is available from the NATS path today.

---

## Agent execution graph (experimental, ADR-0124)

### nova graph agent (experimental, ADR-0124)

```
nova graph agent <capsule-dir> [--format json|dot|mermaid] [-o FILE] [--digest] [--stats]
```

Reconstruct **one run's execution DAG** — which model call invoked which tools,
how calls nested under OTel spans, and the observed sibling order — from records
the capsule already holds (`model-calls.jsonl` + `tool-calls.jsonl` +
`trace.jsonl`). A **projection, not a capture**: read-only, offline, works on any
capsule ever captured (including v0.2), adds no capsule field. Distinct from
`nova lineage` (cross-run causation) and `nova kg` (fleet security graph); spec:
`agent-execution-graph-v0` (`schemas/agent-execution-graph.schema.json`).

The output is **content-addressed**: nodes and edges are canonically sorted and
hashed into a `graph_digest`, so the same capsule always yields byte-identical
JSON — comparing two digests is a cheap "did the control-flow shape change"
check. A `started_at` without a UTC offset is read as UTC when siblings are
ordered, so the host's timezone never changes the result. Three deterministic edge types only (`span_parent`,
`agent_invokes_tool`, `follows`); nothing is inferred beyond what the spans
encode. Calls with no recoverable parentage attach to a synthetic `root` node
with an explicit `reconstruction_note` (`missing_parent`, `orphan_tool_call`,
`unlinked_span`) — never a silent heuristic repair.

```bash
# Canonical JSON graph to stdout
nova graph agent .novafabric/capsules/<run_id>

# Only the content hash — for verify/diff pipelines
nova graph agent <capsule> --digest

# Shape summary: node/edge counts, max depth, max fan-out
nova graph agent <capsule> --stats

# Text exports for rendering elsewhere
nova graph agent <capsule> --format mermaid -o run-graph.mmd
nova graph agent <capsule> --format dot | dot -Tsvg > run-graph.svg
```

- `--format json|dot|mermaid` — `json` is canonical; `dot`/`mermaid` are
  deterministic text exports of the same nodes and edges (no new dependency).
- `--digest` — print only the `graph_digest` line.
- `--stats` — print only `{node_count, edge_count, max_depth, max_fan_out}`.
- `-o / --output FILE` — write to a file instead of stdout.

Exit codes: `0` success, `1` not a readable capsule directory, or a graph source
file (`model-calls.jsonl`, `tool-calls.jsonl`, `trace.jsonl`) that is present but
cannot be used (a symbolic link, FIFO, device, directory, or a file you may not
read), or an `-o FILE` that cannot be written (missing parent directory, a directory,
no permission), `2` bad flags. Such a file is never read as empty: that would print a graph
and `graph_digest` missing every record in it. An absent source file means no
records of that kind. A partially malformed capsule (unparsable lines inside a
readable file) still yields a best-effort graph plus notes.

---

## Lineage store operations (Phase 6, E-3..E-5)

Commands for migrating lineage edges between backends and generating deployment
profiles for cluster-scale lineage infrastructure.

**Reference:** `src/novafabric/cli/lineage_migrate.py`, ADR-0053 ([index](./decisions.md)).

### nova lineage-store migrate

Migrate lineage edges from a Parquet file into a SQLite lineage store (the only target).
Runs dry-run by default; pass `--commit` to actually persist.

```
nova lineage-store migrate [PARQUET] [--db PATH] [--commit|--dry-run]
    [--no-validate] [--from-ocs] [--ocs-tenant TEXT] [--ocs-run-ids TEXT]
    [--ocs-data-dir PATH]
```

| Flag | Default | Description |
|---|---|---|
| `PARQUET` | _(optional)_ | Source Parquet file (deprecated path; the only working source) |
| `--db` | `lineage.db` | Target SQLite database path |
| `--commit` / `--dry-run` | dry-run | Commit to target store (default is dry run) |
| `--no-validate` | off | Skip post-load divergence check |
| `--from-ocs` | off | **Not implemented (planned, ADR-0022):** refuses with exit 1 and writes nothing |
| `--ocs-tenant` | unset | **Not implemented:** passing it exits 2 and migrates nothing (after the `--from-ocs` refusal) |
| `--ocs-run-ids` | unset | **Not implemented:** passing it exits 2 and migrates nothing (after the `--from-ocs` refusal) |
| `--ocs-data-dir` | `.` | Not read: no on-disk ObjectCapsuleStore backend exists for this command |

```bash
# Parquet migration (deprecated)
nova lineage-store migrate edges.parquet --db lineage.db --commit
```

`--from-ocs` used to print `ok loaded=0 … committed=yes` and exit 0 without reading
anything; it now refuses. To rebuild lineage from capsule directories use
[`nova lineage import`](#nova-lineage-import).

Exit codes: 0 = success, 1 = argument error or `--from-ocs` (not implemented),
2 = divergence detected, or `--ocs-tenant` / `--ocs-run-ids` passed (not implemented).

### nova lineage-store profile

Print a docker-compose YAML deployment profile for the chosen lineage backend.

```
nova lineage-store profile [--target kuzudb-vertical|janusgraph-minimal]
    [--node-size TAG] [--rf N] [--image-tag TAG]
```

| Flag | Default | Description |
|---|---|---|
| `--target` | `kuzudb-vertical` | Profile target: `kuzudb-vertical` or `janusgraph-minimal` |
| `--node-size` | `16g-ram-500g-nvme` | Node size tag for `kuzudb-vertical` profiles |
| `--rf` | `3` | Cassandra replication factor (for `janusgraph-minimal`) |
| `--image-tag` | *(unset)* | **Deprecated.** For `kuzudb-vertical`, sets the single `nova-lineage` image tag (falls back to `latest` if unset). For `janusgraph-minimal`, overrides *all three* images (janusgraph/cassandra/novafabric) to the same tag — prefer leaving it unset so each image uses its own independently-pinned default (JanusGraph `1.1.0`, others `latest`) |

```bash
# KuzuDB vertical profile (single-node, NVMe-optimised)
nova lineage-store profile --target kuzudb-vertical --node-size 32g-ram-1t-nvme

# JanusGraph minimal cluster profile (Cassandra RF=3)
nova lineage-store profile --target janusgraph-minimal --rf 3
```

Prints a complete `docker-compose.yml` to stdout.  Pipe to a file or `kubectl apply`.

---

## Metadata DB recovery (BQ-013)

### nova rebuild-metadata-db

Rebuild the metadata database from the manifest chain log using
checkpoint-based replay.  Disaster-recovery path when the metadata DB is lost;
completes in minutes regardless of chain length (AC-1, BQ-013).

```
nova rebuild-metadata-db [--prefix TEXT] [--target-db PATH]
    [--backend s3|minio|ceph_rgw|azure_blob|gcs]
```

| Flag | Default | Env var | Description |
|---|---|---|---|
| `--prefix` | `""` (all tenants) | — | Tenant or `tenant/run_id` to scan, matched on whole components: `acme` selects tenant `acme` only, not `acme-eu` |
| `--target-db` | `nova-metadata-rebuild.db` | — | Path to the output SQLite database |
| `--backend` | `local` | `NOVA_OCS_BACKEND` | Storage backend holding the chain log: `s3`, `minio`, `ceph_rgw`, `azure_blob`, `gcs` (`worm-gcs` extra). `local` is the in-memory test adapter — empty in a new process — and is refused (exit 2) |

`--data-dir` is not supported and exits 2: no object-store backend reads a local directory.
(Before 2026-10-23 it was forwarded to the adapter — the in-memory `local` backend ignored it
and the command printed "Done" with 0 capsules, a false success on a disaster-recovery path,
while every real backend failed with a `TypeError`.) `POST /api/admin/rebuild-metadata-db`
applies the same rule and answers `ok: false` for the `local` backend.

```bash
# Rebuild every tenant from an S3 Object Lock bucket
NOVA_OCS_BACKEND=s3 nova rebuild-metadata-db --target-db recovered.db

# Rebuild a single tenant from an S3 backend
NOVA_OCS_BACKEND=s3 nova rebuild-metadata-db \
    --prefix acme \
    --target-db acme-recovered.db
```

Prints per-step progress, total capsules found, elapsed time, and any integrity
warnings.  The output SQLite file is ready for use as a replacement metadata DB.
A commit is rebuilt only when its own record names the tenant and run of the key path it
is stored under. A chain written before tenant and run ids had to be single key segments
(a `/` in either, e.g. tenant `acme/x`) is listed under another tenant's run and is skipped,
with a warning that counts the skipped commits; those capsules are not in the rebuilt DB.

**Reference:** `src/novafabric/cli/rebuild.py`, `src/novafabric/object_capsule_store/rebuild.py`.

---

## Trust layer commands (v0.4)

### nova scan-secrets \<capsule\>

Read-only inspection of a capsule's `redaction-proof.json`. Reports findings without
modifying the capsule. Designed as a CI gate.

A replay result directory can be given too (works today). Its `replay_result.yaml` is read with the
same secret rules, whether or not the directory holds a proof; findings name that file and count for
`--fail-on` (`--json` adds `replay_result`). Without a proof the command still exits `1`, or `2` when
`--fail-on` is met. A `replay_result.yaml` that cannot be read is listed as not scanned, and
`--fail-on` does not exit `0` over it.

```bash
nova scan-secrets ~/.novafabric/capsules/01HXAY7M5JZ8R7K4P9DPBYK2WX/
nova scan-secrets <capsule> --fail-on critical    # exit 2 on any critical finding
nova scan-secrets <capsule> --fail-on high        # exit 2 on critical or high
nova scan-secrets <capsule> --json                # emit the proof as JSON to stdout
```

Options:
- `--fail-on {critical,high,medium,low,info}` — exit 2 if any finding has severity at or above the threshold. Tab-completion available via `nova --install-completion`.
- `--json` — emit the full redaction proof as parseable JSON

Exit codes: `0` (clean or below threshold), `1` (missing proof / invalid input), `2` (threshold exceeded).
A capsule whose seal does not verify (for example a broken signature over unchanged files) is said
on stderr with the reason (`--json` adds `seal_status` and `seal_reason`), and `--fail-on` does not
exit `0` over it (works today).
The recorded proof says nothing about a file added after sealing, so such files are scanned by
this command with the same rules, listed on stderr as outside the seal, and counted by
`--fail-on` (`--json` adds `outside_seal`). A sealed file edited after sealing is reported as
**tampered**, and `--fail-on` does not exit `0` over one, over an uncovered proof, or over a file
it could not scan. The dashboard route reports `outside_seal_files`, `tampered_files` and
`not_scanned`.
A proof that is not valid JSON, not an object, or holds a finding without a known severity is
invalid input: one `malformed redaction-proof.json` line on stderr, exit `1`. The summary counts
the `findings` list, the same list `--fail-on` gates on.

---

### nova assure \<capsule-path\> (v0.25, E-10)

Run OWASP Top 10 for LLM (2025) evidence checks against a captured capsule.

```bash
nova assure ~/.novafabric/capsules/01HXAY7M5JZ8R7K4P9DPBYK2WX/
nova assure ~/.novafabric/capsules/01HXAY7M5JZ8R7K4P9DPBYK2WX/ --format json
nova assure ~/.novafabric/capsules/01HXAY7M5JZ8R7K4P9DPBYK2WX/ --format json > assurance.json
nova assure ~/.novafabric/capsules/01HXAY7M5JZ8R7K4P9DPBYK2WX/ --require LLM02,LLM05
```

Performs 10 deterministic checks against capsule artifacts, verifies a sealed capsule's seal, and fails evidence that is visibly incomplete:

| Check | OWASP Category | What is verified |
|---|---|---|
| LLM01 | Prompt Injection | recorded attempts in `facets.safety.injection` and `.jailbreak`: FAIL for an allowed injection or an allowed `confirmed` jailbreak, WARN for an allowed jailbreak that is `suspected` or has no verdict, otherwise SKIP. Never PASS |
| LLM02 | Sensitive Info Disclosure | the redaction proof's `findings_count.total` is 0 and it records no `unsafe_skips` (a secret kept unredacted); FAIL when `redaction-proof.json` is absent, unusable, not this run's (`capsule_run_id` differs from `run_id`), or does not list its scanned files with none skipped; SKIP when the capsule's seal does not cover it |
| LLM03 | Supply Chain | a non-empty `env.lock` + `novafabric_version` recorded |
| LLM04 | Data/Model Poisoning | the sum of `gen_ai.usage.input_tokens` over the model calls < 100,000 |
| LLM05 | Improper Output Handling | `tool-calls.jsonl` holds a record with a `tool_call_id` for every call `tool_call_count` records, and no id twice |
| LLM06 | Excessive Agency | tool/model call ratio < 10 (warn) / < 50 (fail) |
| LLM07 | System Prompt Leakage | no response reproduces a recorded system (or developer) message of 40+ characters, whitespace-normalised; SKIP when no system message is recorded, or a call with one records no reply (tool-call arguments are not compared) |
| LLM08 | Vector/Embedding Weakness | nothing about retrieval or embeddings: SKIP when a non-empty `replay.yaml` is recorded, FAIL when it is missing. Never PASS |
| LLM09 | Misinformation | no output is checked for correctness: SKIP when `trace.jsonl` has ≥1 record with a string `span_id`, FAIL when it does not. Never PASS |
| LLM10 | Unbounded Consumption | `duration_ms` < 1,800,000 (warn) / < 3,600,000 (fail) |

Releases up to v0.107.0 read LLM02, LLM04 and LLM07 from fields no capsule carries (`secrets_found`, `tokens.input`, a `level: DEBUG` record with a `system_prompt` key), so the three passed for every capsule.

A check never reports PASS on evidence the capsule's seal does not cover (a file added or changed after sealing, or any file besides `capsule.yaml` under a seal made before `evidence_digests`): it reports SKIP, insufficient evidence. A FAIL or WARN stays. `--require` of such a check exits `1`. A broken seal (unreadable, empty or not an envelope, or a manifest that is not the signed one) covers nothing. So on a capsule sealed before `evidence_digests`, every check that reads a file other than `capsule.yaml` (of LLM02 to LLM05 and LLM07 to LLM09, those whose file the capsule holds) reports SKIP, and the integrity line is `unbound_evidence`, so the command exits `1`: a seal that names no file vouches for none. The `Integrity:` line verifies the seal's signature (no signer required); only `nova verify` with trust anchors proves who sealed a capsule. Exports differ on purpose: a seal made before per-file digests is accepted by an export, which says so (`--strict` refuses it).

Releases up to v0.110.0 reported LLM01 as PASS whenever `redaction-proof.json` existed, without reading it, and as FAIL when it did not. A redaction proof records secret scanning, not prompt injection, so neither verdict was supported. LLM01 no longer reads the proof. A capsule with no redaction proof still makes `nova assure` exit `1`: LLM02 now reports FAIL for it (up to v0.110.0 it reported SKIP), because the proof is a [required capsule file](concepts.md).

SKIP means the category was not assessed. It is neither a finding nor a clean result: the overall status is `FAIL` if any check fails, else `WARN` if any warns, else `PASS`, so an overall `PASS` can include skipped checks. They are listed in `not_assessed` (JSON), on the `Not assessed:` line of the text report, and on the `Overall:` line itself: a PASS with gaps reads `PASS for 7 of 10 checks; not assessed: LLM01, LLM08, LLM09`. Because LLM01, LLM08 and LLM09 never pass, every report has at least those gaps unless one of them fails or warns.

**A static assessment.** `nova assure` reads the files of one finished run. It runs no detector, sends no attack, does not step in while the agent runs and measures no detector's effectiveness, so no verdict says that an attack was prevented. A **runtime** OWASP LLM Top 10 crosswalk, which would gather a run's recorded safety objects under each category with the detector and input span they came from (requirement NF-135, ADR-0145), is **future design**: it is not implemented and has no target version.

**LLM01 records.** A record states what a detector reported and what the guardrail did with the attempt (ADR-0145). The result names that detector; it does not say the detector was right or that the attack worked. A blocked or rewritten attempt, a `benign` jailbreak verdict, a record with no disposition and no record at all are SKIP: none of them shows that no attack got through.

**No PASS without usable evidence.** A check that cannot use what it reads does not pass:

| What the capsule holds | Result |
|---|---|
| A required file is missing, empty or the wrong shape (`redaction-proof.json`, `env.lock`, `replay.yaml`, `trace.jsonl`) | FAIL |
| A redaction proof with no usable count, from another run, contradicting itself, or not showing what was scanned | FAIL |
| Fewer distinct `tool_call_id`s than `tool_call_count` | FAIL |
| A `tool_call_id` on more than one record (an id is unique within a capsule) | FAIL (LLM05) |
| A count or duration that is missing, negative or not a number; an absurdly large count | SKIP |
| A model call with no input token count, or `0` (what is recorded when no usage was seen) | SKIP |
| A model call with a system prompt but no recorded reply, as after a failed call or an unparsed response | SKIP (LLM07) |
| Tool call records beside `tool_call_count: 0` | SKIP |
| A JSON Lines file with an unreadable line (a finding in the readable lines still reports) | SKIP, and the report is `FAIL` as incomplete (see **Completeness** below) |
| A file that cannot be parsed or read safely | no report, exit `2` |

**What the verdicts do not cover.**

| Kind of evidence | What `nova assure` does with it |
|---|---|
| Secret redaction (`redaction-proof.json`) | LLM02 only. It says nothing about prompt injection |
| Recorded attack attempts (`facets.safety.injection`, `.jailbreak`) | LLM01 only. An allowed attempt is FAIL or WARN; anything else never becomes PASS |
| Other detector observations (`facets.safety.decisions`) | Not read |
| Authorization and enforcement decisions | Not read. A recorded decision is not proof that it was enforced |
| Unknown: nothing in the capsule assesses it | SKIP, listed in `not_assessed`, never counted as a pass |
| Seal signature, timestamp, transparency log, evidence digests of a sealed capsule | Verified as `nova verify` does, with the anchors `novaseal.yaml` configures (see **Integrity** below) |
| Signer identity | Reported as `signer_trust`, **not required**. Run [`nova verify --ca-bundle`](#nova-verify-capsule) to require yours |
| Events that were never written | **Not visible.** `completeness` is never "complete" |

**Integrity.** The report's `integrity` field (the `Integrity:` line of the text report) is:

| `integrity` | Meaning | Effect |
|---|---|---|
| `digests_match` | the seal verifies, every file it names has its sealed digest, and `capsule.yaml` matches the signed payload's fields | none |
| `unsealed` | there is no `.seal`; no seal is required, and the log shows none was removed | none |
| `digest_mismatch` | a file or `capsule.yaml` differs from what was sealed; `integrity_detail` names it | FAIL, exit `1` |
| `seal_invalid` | the files match the envelope and the seal does not verify: signature, certificate, timestamp token, log entry, capsule id, recorded capture tampering, or a link or special file in the capsule. Also a [removed seal](architecture/sealing-and-verification.md#a-removed-seal) | FAIL, exit `1` |
| `unbound_evidence` | the seal verifies but records no evidence digests at all (as older releases did), so it covers none of the files | FAIL, exit `1` |
| `unverifiable` | `.seal` is present but its envelope is missing, unreadable or not an envelope, or `novaseal.yaml` cannot be used | FAIL, exit `1` |

A seal that verifies is **not** proof of who sealed: anyone can seal a capsule with their own key. `signer_trust` (the `Signer:` line) is `self-asserted` unless an anchor configured in `novaseal.yaml` vouches for the signer (`local-ca-pinned`, `ca-anchored`), and `not_checked` when no seal verified. When `novaseal.yaml` sets `ca_bundle`, a seal whose signer that chain does not vouch for is `seal_invalid`; an unsealed capsule is still not failed. Other files derived after sealing (such as a C2PA manifest) do not fail. A file the signed manifest names with a `*_ref` field does count if it was added after sealing.

**Completeness.** `completeness` (the `Completeness:` line) is `incomplete`, and the report FAIL with exit `1`, when a top-level `*.jsonl` file has an unreadable line or cannot be read, the capture stopped part way, or `tool-calls.jsonl` holds fewer distinct `tool_call_id`s than `tool_call_count`; `completeness_detail` names each. Otherwise it is `unknown`: nothing in a capsule shows that every event of the run was recorded.

Removing `.seal` can leave an `unsealed` capsule, which can PASS: `nova assure` does not require a seal, and `--require` cannot demand one. Only where the configured NovaSeal log records the run does a removal fail, as in `nova verify`. A PASS on an unsealed capsule says nothing about whether it was edited.

**Requiring checks.** `--require` names checks that must be PASS for this run, for a CI gate:

```bash
nova assure <capsule> --require LLM02,LLM05 --require LLM10
```

A required check that is FAIL, WARN, SKIP or absent makes the command exit `1` and prints `Required but not PASS: ...`. It does not change any check status or the overall status. An id that is not `LLM01` to `LLM10` exits `2` before anything is read. LLM01, LLM08 and LLM09 can never be PASS, so requiring one always exits `1`. The JSON report adds `required` and `required_not_passed`.

Options:
- `--format {rich,json}` — Output format: `rich` (default, colored table) or `json`. Tab-completion available via `nova --install-completion`.
- `--require IDS` — comma-separated check ids that must be PASS. Repeatable.
- `--strict` — also exit `1` when the capsule holds a file its seal does not cover (added after sealing), as `nova verify --strict` does. Plain `nova assure` lists such files under `Not covered by the seal` (`--format json`: `not_covered_by_seal`), skips any check that would rest on them and exits `0`. An unsealed capsule has no such files.

Exit codes: `0` = no FAIL and every `--require` check PASS, `1` = any FAIL (a check, the seal or completeness), an unmet `--require`, or `--strict` with a file outside the seal, `2` = unknown `--require` id, capsule path not found, or a file a check reads (`capsule.yaml`, `redaction-proof.json`, `env.lock`, `replay.yaml`, `model-calls.jsonl`, `trace.jsonl`, and `tool-calls.jsonl` when `capsule.yaml` records a tool call count) is present but unusable: a link (dangling ones too), FIFO or directory, or YAML or JSON that does not parse.

---

### nova redact \<capsule\>

Re-scan a capsule with the built-in credential rules (API keys and tokens; there are no rules
for personal data) and update its `redaction-proof.json`. The proof carries a `chain_hash` and
is not signed. Two modes:

**Mode 1 — metadata-only** (no re-scan, edits the existing proof in place):

```bash
nova redact <capsule> --mark-unsafe-skip <finding_id> --rationale "test fixture"
nova redact <capsule> --clear-unsafe-skips
```

**Mode 2 — re-scan** (default):

```bash
nova redact <capsule>
nova redact <capsule> --strategy-override openai-api-key:hash
nova redact <capsule> --strategy-override github-token:drop
```

Options:
- `--strategy-override RULE:STRATEGY` — `mask` (default), `hash` (SHA-256 first-8), or `drop` (remove). Repeatable. An unknown rule id or strategy exits `2`.
- `--mark-unsafe-skip FINDING_ID` (with `--rationale`) — record a user-acknowledged false positive. The capsule's existing `unsafe_skips` are preserved across re-scans by default.
- `--clear-unsafe-skips` — drop all `unsafe_skips` before writing.
- `--review` — interactive triage (requires a TTY; v0.4 stub: exits 2 if no TTY, full triage UI **planned**).
- `--force-unseal` (with `--rationale`) — redact a **sealed** capsule (works today). See below.

**Sealed capsules.** The seal holds one SHA-256 per evidence file, so a capsule with a `.seal/`
directory is refused (exit `2`) and nothing is changed. `POST /api/runs/{run_id}/redact` answers
`409`, the run list marks such runs `sealed: true`, and the dashboard disables its redact buttons.
Earlier releases rewrote a sealed capsule in place, after which `nova verify` failed.

```bash
nova redact <capsule> --force-unseal --rationale "a newer rule found a key"
```

This removes the seal and then redacts:

- `.seal/` is renamed to `.seal.unsealed-<UTC time>/`; nothing is deleted.
- `unseal-record.json` records who, when, why and where the old seal is. It is written after the
  rename, so it never describes a removal that did not happen.
- `evidence_digests` is removed from `capsule.yaml`; the removed block is kept byte for byte as
  `.seal.unsealed-<UTC time>/evidence_digests.removed.yaml`, named in the record and by
  `nova verify`. The record's `evidence_digests_offset` is the byte offset the block was at. A
  manifest it cannot be cut out of cleanly is refused (exit `2`).
- `nova verify` then exits `1` and reports the capsule as `UNSEALED`, with the record
  (`--json`: `"sealed": false, "unsealed": true`).
- Deleting or purging the capsule still needs the sealed-capsule override.
- If a step fails after the rename, the command says `UNSEALED, nothing redacted`, exits `2` and
  says what to do. Usually that is to run `nova redact` again (no flag needed): it first moves the
  left-over `evidence_digests` out of `capsule.yaml`. If the seal could not be recorded or put
  back, it names the directory to rename to `.seal/`. Until then
  `POST /api/runs/{run_id}/redact` answers `409`.
- Only one command at a time can remove a capsule's seal; a second one is refused (exit `2`).
  Where the filesystem cannot lock a directory, the command warns and goes on.

**The record is not tamper-evident by itself.** It is unsigned, and anyone who can write the
capsule can edit or delete it. `nova verify` reports a `.seal.unsealed-*` directory that no record
names as `UNSEALED (inconsistent)` and exits `1`, and `nova assure` and the exports treat such a
capsule as [a removed seal](architecture/sealing-and-verification.md#a-removed-seal). Deleting the record and the kept directories
together is reported by `nova verify` as `TAMPERED` when the NovaSeal log on this host holds the
run ([a removed seal](architecture/sealing-and-verification.md#a-removed-seal)); elsewhere the
capsule looks never sealed, so keep a copy elsewhere if you need proof.

To check the old seal, work on a copy: insert the kept block back into `capsule.yaml` at
`evidence_digests_offset`, rename the kept directory to `.seal/` without that block file, and run
`nova verify`. It passes only if the sealed files are unchanged, so a file that the redaction
rewrote has to be restored from your own backup first.

`--mark-unsafe-skip` cannot be combined with `--strategy-override` or `--review` (exit `1`,
nothing changed): a re-scan issues new `finding_id`s.

A seal that already fails verification is not removed (exit `2`): run `nova verify` first. The kept
seal holds a copy of the manifest as it was sealed; `nova redact` does not rescan `capsule.yaml`.

`unsafe_skips` block `nova export-evidence` unless `--allow-unsafe-skips` is passed.

Exit codes: `0` (proof written), `1` (missing proof, unknown `finding_id`, or missing `--rationale`, also with `--force-unseal`),
`2` (usage error, including a sealed capsule without `--force-unseal`, one whose seal cannot be removed, a failure after the seal was removed, an unknown rule id or strategy, or an existing `redaction-proof.json` that is not a regular file holding a proof
with a findings list; nothing is changed).

---

### nova comment add | list (experimental, ADR-0121)

Append-only human annotations on capsule evidence — a reviewer's note, an auditor's
rationale, a "this dataset was mislabelled upstream" flag — stored as one JSON line per
comment in an optional `comments.jsonl` inside the capsule, mirroring `scores.jsonl`
(ADR-0099). Comments are **asynchronous evidence annotations, not live chat**: they are
immutable, travel with the capsule, work fully offline, and are covered by the capsule
Merkle root at Evidence-Bundle time exactly like any other capsule file. A capsule
without `comments.jsonl` stays valid (additive-only; the Run Capsule schema is untouched).
Record contract: [`schemas/comment.schema.json`](../schemas/comment.schema.json).

There is no in-place edit and no destructive delete (append-only invariant): an **edit**
is a new comment with `--reply-to <comment_id>`; a **delete** is a **tombstone** comment
(`--tombstone --reply-to <id>`) — the retracted bytes stay in the file and `list` simply
hides them by default.

`comments.jsonl` is read and appended without following a link: a symlink, FIFO or
directory at that name is refused with an `Error:` line (exit 1, nothing read or
appended), and a capsule that holds a symlink has no subject digest (`Error: cannot
address capsule`, exit 2). A record longer than 16 Mi characters is refused the same way
(exit 1) after reading at most that much of it, so a log that is one endless line cannot
exhaust memory.

A sealed capsule takes no comments (works today): `comment add` exits `2` and writes
nothing, because `nova verify --strict` fails on a file the seal does not cover. `list` and
`thread` still read the comments it holds.

Scope: single capsule.

```bash
nova comment add --subject <capsule-dir> --body "retrieval pulled a stale doc — blocking promotion"
nova comment add --subject <capsule-dir> --body "confirmed fixed" --reply-to 01HXB0K3M7QM4YZ2K7N9DPBYK2
nova comment add --subject sha256:<hex> --capsule <capsule-dir> --kind span --body "this span is the culprit"
nova comment add --subject <capsule-dir> --tombstone --reply-to 01HXB0K3... --body "retracting: false alarm"
nova comment list --subject <capsule-dir>            # write order; tombstoned comments hidden
nova comment list --subject <capsule-dir> --all      # full audit trail, raw records
nova comment list --subject <capsule-dir> --json
```

`--subject` accepts a capsule directory (resolved to a stable content-addressed root
digest that excludes the annotation stream itself, so every comment on a capsule shares
one subject) or a `sha256:<hex>` digest (then `--capsule <dir>` locates `comments.jsonl`).
`asset://<type>/<name>@<version>` subjects annotate **registry assets** rather than
capsules. They are stored in the registry's `asset_comments` table (assets have no
capsule log), but are the same records with the same append-only semantics — threads,
tombstones and the secret gate behave identically:

```bash
nova comment add --subject asset://model/summarizer@1.2.0 --kind asset \
  --body "eval regression on the finance set — do not promote"
nova comment list --subject asset://model/summarizer@1.2.0
```

`--subject` and `--kind` must agree: an `asset://` ref requires `--kind asset`, and
`--kind asset` requires an `asset://` ref (exit 2 otherwise).

`nova comment thread <comment-id> --subject <capsule-dir>` resolves the reply chain
containing a comment, root first, indenting each level (or `--json` for the raw array):

```bash
nova comment thread 01HX... --subject <capsule-dir>
nova comment thread 01HX... --subject <capsule-dir> --json
```

Resolution is bounded and defensive, because an append-only log can legitimately hold
malformed links: a reply whose parent is missing is treated as an **orphan root**, not an
error, and a reply **cycle** is reported (exit 1) rather than looped over. An unknown
comment id exits 1.

**Secret hygiene is mandatory (ADR-0009):** the body passes the same secret-scan rules as
every other capsule text before storage. A body that trips a secret pattern is **refused**
(exit 3, and the secret is never echoed back); `--redact` masks the match in place
(`[REDACTED:<rule_id>]`) and records `redaction_applied: true` on the comment. A body
emptied by redaction is refused.

Options (`add`):
- `--body TEXT` (required) — free text, secret-scanned
- `--author ID` — defaults to the local username (self-asserted in local mode)
- `--kind {capsule,span,run,score,asset}` — what the subject addresses (default `capsule`; use `asset` with an `asset://` subject)
- `--reply-to COMMENT_ID` — thread a reply / supersede a prior comment
- `--tag LABEL` — repeatable free labels
- `--tombstone` — retract the comment named by `--reply-to`
- `--redact` — mask secret matches instead of refusing
- `--json` — print the stored record

Options (`list`): `--all` (raw audit trail, no tombstone folding), `--json`.

Exit codes: `0` (ok), `1` (invalid `comments.jsonl`), `2` (usage / unsupported subject),
`3` (body refused by the secret gate).

---

### nova annotate (experimental, ADR-0118)

Human annotation queues: route review subjects (capsules or spans) to human reviewers,
track each item through `pending → assigned → completed` (with an optional maker-checker
`checker_pending` step), and land every completed annotation as a typed, `HUMAN`-source
`Score` in the subject capsule's append-only `scores.jsonl` (or the
[score store](#score-store-experimental) when the capsule is sealed) — the exact evidence
path every other score uses (ADR-0099). The metrics a reviewer grades are **score configs**
(ADR-0117), referenced by name; a queue cannot be created until each criterion is
registered with `nova eval score config add`. Queue/item workflow state lives in the
local registry SQLite DB (local-first, offline); annotation is entirely off the live
workload path. Record contracts:
[`schemas/annotation-queue.schema.json`](../schemas/annotation-queue.schema.json) and
[`schemas/annotation-queue-item.schema.json`](../schemas/annotation-queue-item.schema.json).

```bash
nova eval score config add --name factuality --value-type boolean --description "Factually correct?"
nova annotate queue create --name hallu-review --criteria factuality [--require-checker] [--policy manual]
nova annotate queue add hallu-review --capsule <capsule-dir>          # enqueue the capsule
nova annotate queue add hallu-review --capsule <dir> --subject sha256:<hex> --kind span
nova annotate queue populate hallu-review [--dry-run] [--json]        # enqueue everything matching the selector
nova annotate queue list [--json]                                     # queues + per-state progress
nova annotate queue show hallu-review [--json]
nova annotate next --queue hallu-review --as reviewer:a               # claim (round-robin)
nova annotate next --item <item_id> --as reviewer:a                   # claim a named item (manual)
nova annotate submit <item_id> --score factuality=true [--as reviewer:a] [--skip-criterion NAME]
nova annotate confirm <item_id> --as reviewer:b                       # checker step (SoD)
nova annotate skip <item_id> --note "out of scope"                    # terminal, writes no score
```

`queue create --select KEY=VALUE` (repeatable) sets the queue's `subject_selector`; keys are
`subject_kind`, `run_ids`, `tool_names`, `tags` (comma-separated lists) and `sample` (a
fraction). `queue populate --capsule-dir DIR` scans another capsule root (default:
`$NOVAFABRIC_CAPSULE_DIR`, then `$NOVAFABRIC_HOME/capsules`).

`queue populate` enqueues every stored capsule matching the queue's `subject_selector`
(all present keys ANDed). It is **idempotent** — a subject already queued is skipped, so
re-running after new capsules land adds only the new ones, which makes it safe to
schedule. A `sample` fraction is applied **deterministically** (hash of the subject
digest), so repeat runs choose the same subjects: an auditor asking "why was this run
reviewed and that one not?" gets a stable answer rather than "chance". A span-scoped
queue refuses auto-population, since spans are not enumerable from the capsule store.

`submit` validates every queue criterion against its score config **before any write**
(all-or-nothing: a bad value, missing criterion, or missing capsule appends nothing and
the item stays `assigned`, retryable), then appends one `HUMAN` score per criterion with
`evaluator_id` = the assignee and `eval_card_digest` = the config's `content_digest`
(content-addressed provenance). The submission — and, on `--require-checker` queues, the
checker's confirmation — is Ed25519-signed with the reviewer's keyring key (ADR-0058
paths); fingerprints and signatures are carried in the item record's `extensions`. The
checker's identity **and** key fingerprint must both differ from the maker's (separation
of duties, ADR-0003 pattern). `confirm` **never creates a key**: a checker identity with no
keyring key is refused (exit 1) until `nova promote keygen --identity <checker>` has made
one, since a key minted on the spot would let one person confirm their own work under a
second name. When a signer trust list exists (`NOVAFABRIC_PROMOTE_SIGNERS`, else
`$NOVAFABRIC_HOME/promote-signers.yaml`, the same file `nova promote approve` reads,
ADR-0312), the checker's key must also be bound to the `--as` identity with the
`approver` role, and the identity the maker's key is bound to must be a different one, so
two keys bound to one person count as one person. A trust list that exists but cannot be
parsed refuses every confirmation. Without a trust list, identity is the name typed and
only the fingerprint check applies. A bare `--capsule` enqueue uses the capsule's
content-addressed root digest **excluding the annotation streams** (`scores.jsonl`,
`comments.jsonl`), so successive review rounds share one stable subject.

**Planned (not yet implemented):** evidence-bundle/NovaSeal sealing of completed
scores (`--seal` is recorded and warns; ADR-0118 P5); server-mode multi-user assignment.
(Corrected: automatic queue population by evaluating `subject_selector` over stored
capsules — described above as `nova annotate queue populate` — shipped in ADR-0118 P2;
an earlier version of this note called it not-yet-implemented, which was stale.)

Exit codes: `0` (ok, including an empty-queue `next`), `1` (validation / state /
separation-of-duties refusal), `2` (usage).

---

### nova score submit (experimental, ADR-0119)

Submit one **externally-computed** evaluation score — from a CI job, a third-party
LLM-as-judge, a human tool, a batch scorer — for a target capsule, appended to its
`scores.jsonl` or, when it is sealed, to the [score store](#score-store-experimental). This is the documented ingest surface over the same evidence-grade
`Score` record every other score uses (ADR-0099): NovaFabric records the value, it
never runs the evaluator (no model call, no paid API). Fully offline: no server, no
internet. The same validation core backs the SDK (`novafabric.scores.submit`) and the
optional server endpoints (`POST /api/runs/{run_id}/scores` on the dashboard,
`POST /v0/capsules/{run_id}/scores` on `nova server`). Contracts:
[`schemas/score-submission-request.schema.json`](../schemas/score-submission-request.schema.json)
and [`schemas/score-submission-response.schema.json`](../schemas/score-submission-response.schema.json).

```bash
nova score submit --capsule <capsule-dir> \
  --name answer_correct --value 0.87 --value-type numeric \
  --evaluator "ci://acme/repo#judge@v3" --source code \
  --subject sha256:<hex> --eval-card sha256:<hex> \
  [--subject-kind span|capsule] [--score-id <ulid>] [--supersedes <score_id>] [--run-id <ulid>] [--json]
```

`--subject-kind` says what `--subject` names (default `span`).

Validation is **fail-closed** — on any rejection nothing is written:

- **Well-formed**: all shipped `Score` invariants (ULID ids, `sha256:` digests,
  value/value-type agreement).
- **Config-valid** (ADR-0117): a value violating the score config governing `--name`
  is rejected; with no matching config the score is accepted and the `--json`
  envelope reports `config_bound: false`.
- **Subject anchored**: `--subject` must be a digest that exists in the target
  capsule (its stable root digest, current Merkle root, manifest digest, or any
  digest recorded in the capsule's top-level evidence files).
- **Append-only**: a correction is a *new* record whose `--supersedes` names an
  existing `score_id` with the same `--name` and `--subject` (a correction of another
  metric or subject is refused as `supersedes_not_found`); prior lines are never
  edited or removed. Every reader that
  aggregates or gates (`nova query`, `nova experiment compare`, `nova diff
  --significance`, the registry significance gate) uses the correction in place of the
  record it supersedes, so in a chain A ← B ← C only C counts; the original stays in
  `scores.jsonl` for audit.
- **Idempotent**: re-running with the same client-minted `--score-id` and body is a
  no-op that echoes the stored record; the same `--score-id` with a different body
  is refused (idempotency-key collision).

On success the appended (or replayed) record is echoed to stdout as JSON
(`--json` wraps it in the full `{score, idempotent_replay, config_bound}` envelope).
On rejection a structured `{"error": <code>, "message": …}` line goes to stderr.
Exit codes: `0` (ok, including an idempotent replay), `1` (rejection), `2` (usage, an
unusable capsule — `capsule_unusable` — a seal that does not verify — `seal_invalid`, naming the
capsule directory and reason code (the HTTP routes answer 409) — or `io_error`: the capsule or the score-config
registry could not be read or written, e.g. an unreadable `scores.jsonl`, a full disk, a
locked registry database; nothing is appended).

---

### Score store (experimental)

A seal covers a capsule's files, so a score written after sealing does not go into the
capsule. It goes to `$NOVAFABRIC_HOME/scores/<run_id>/<seal id>.jsonl`, one `Score` per
line as in `scores.jsonl`, where the seal id is the SHA-256 of the signed payload. The
capsule's bytes and root stay as sealed, and `nova verify --strict` still passes. An
unsealed capsule keeps its own `scores.jsonl`.

The run id comes from the capsule, so one that is not a single path component is refused, and
no link below `$NOVAFABRIC_HOME` is followed. The local file store is the only store today; a
server-mode store is planned.

- **Writers:** `nova experiment run`, `nova eval score add --capsule`, `nova eval offline
  --emit-score`, `nova score submit` (with the SDK and the server endpoints), `nova annotate
  submit` and `nova eval import-inspect`. Each verifies the seal first: a seal that does not
  verify refuses the write. `nova experiment run` still finalizes and prints its result, then
  says which scores were not stored and exits 2; comparing such a record fails on them.
- **Reading under a broken seal:** what exists is returned with a `seal_invalid` finding: on
  stderr for `nova eval score list`, in `findings` for `GET /api/runs/{run_id}` and
  `GET /v0/capsules/{run_id}`, and in the notes of the HTML capsule view. The dashboard does
  not show the finding yet.
- **Readers** see both the capsule's `scores.jsonl` and the store: `nova query`, `nova
  experiment compare`, `nova diff --significance`, `nova eval score list`, the inter-rater,
  suite-chain and Inspect export commands, the promotion gate and the capsule HTML view.
- **Removal and backup:** deleting or purging a capsule removes its stored scores, and
  `nova backup` carries them.
- **Limits** (the store is experimental):
  - Stored scores are **not signed**, and the seal does not cover them.
  - They are **not carried** in exported evidence bundles, or with a capsule you copy or push
    somewhere else. `nova validate` and `nova ledger anchor` check the capsule only.
  - They are **found only under the same `NOVAFABRIC_HOME`** they were written under. No
    command has a `--data-dir` option for the score store today.
  - The server storage quota **does not count** them.

---

### nova export-evidence \<capsule\> --output \<bundle.zip\>

Build a signed Evidence Bundle ZIP per [ADR-0011](./decisions.md). Signs with a
local ed25519 key; optionally publishes the DSSE envelope to a Rekor transparency log
when `--sigstore` and `NOVA_REKOR_URL` are both set. The ZIP holds
a copy of the capsule, its lineage edges, the JSON schemas, Ed25519-signed in-toto DSSE attestations, and a `manifest.json` with a SHA-256 for every file plus the verification recipe ([full list](architecture/sealing-and-verification.md#what-is-in-the-bundle)).

A capsule whose `.seal/` is present and **fails verification** is refused: exit `2`, no file
is written.

**Every export that carries capsule files or signs a statement applies the same seal rule** (works
today): `export-evidence`, `export-blob`, `export-rocrate`, `export-c2pa`, the finance
packs, `export` (HTML), `lineage export-prov`, `eval export-inspect`, `session export`,
`audit bundle`, the signed `evidence` statements and their HTTP routes (`409`). The regulatory
reports (`export-annex-iv`, `export-nis2`, `export-hipaa-proof`, `euaiact export`) are written and
carry a `seal_status` instead: see
[which exporters refuse a broken seal](standards-conformance.md#which-exporters-refuse-a-broken-seal).

- A sealed file edited after sealing refuses the export. No flag waives it.
- A file added after sealing is left out of what is exported, and the command says so on stderr.
- The seal is verified with the `novaseal.yaml` profile `nova assure` loads, so a `ca_bundle` pin
  applies. A profile that cannot be loaded refuses a sealed capsule.
- A seal made before per-file digests is accepted and said to be one.
- A capsule with no `.seal` exports as before, unsigned. An unsealed capsule, or one whose seal verifies, is exported. `nova verify` on a
bundle checks the bundle's signatures, **not** the seal inside the capsule copy, so for a
bundle you received, unzip it and also run `nova verify` on the directory under
`run-capsule/` (bundles built by earlier releases were not refused at export).

```bash
nova export-evidence <capsule> --key ~/.novafabric/keys/signing_key.pem --output evidence.zip   # the key `nova init` wrote
nova export-evidence <capsule> --key key.pem --output e.zip --allow-unsafe-skips
```

Options:
- `--key PATH` (required) — PEM-encoded ed25519 private key
- `--output, -o PATH` (required) — output ZIP path
- `--allow-unsafe-skips` — permit export when redaction-proof.json contains `unsafe_skips`. The
  export policy still sees the real count and may refuse (exit 1), see
  [Policy and governance](#policy-and-governance-v08). The flag is also required for a
  `redaction-proof.json` the capsule's seal does not cover. With it, the check is skipped, never
  counted: the bundle carries no redaction attestation for that run, the signed run statement says
  `redaction_check: LLM02 skipped (unsafe)`, and the policy sees one more unsafe skip.
- **An unusable redaction proof is refused** (works today): a `redaction-proof.json` that is not a
  JSON object, or lacks a value the redaction attestation states (`proof_id`, `chain_hash`,
  `findings_count.total`, `scanner.name`), is named in the error: exit `2`, no file written.
- **Files the seal does not cover** (works today; added after sealing) are **not in the
  bundle**, unless `--include-derived` carries one. The signed run statement lists each one under `not_covered_by_seal` (path and sha256),
  the command says so on stderr, and `nova verify <bundle>.zip` prints the list. Derived files
  written after sealing are therefore not exported by default.
- `--include-derived` — carry `c2pa-manifest.json`, `aibom.json` and `system-card.intoto.json`,
  when added after sealing, under `derived/`, outside the seal. Each is secret-scanned first.
  It applies to this command for a single capsule only; no other export carries them.
  `nova verify <bundle>.zip` refuses a carried file claimed outside its own run's prefix.
  `nova verify` in 0.107.0 and 0.114.0 passes a carrying bundle without any note. Details:
  [Evidence Bundle export](user-guide.md).
- **What the seal did not cover** (works today): a capsule sealed before per-file digests still
  exports, and the signed run statement says `seal_coverage: files not individually covered by the
  seal (seal predates per-file digests)`. `nova export-evidence`, `nova verify <bundle>.zip` and the dashboard
  print both notes (API field `seal_notes`). A note does not fail verification.
- `--strict` — **a seal that exists must cover everything.** Refuses a capsule holding any file its seal does not cover, added after sealing or
  sealed before per-file digests: exit `1`, no file written, the files named (`files-not-covered`,
  as `nova verify --strict`). A broken or edited seal is refused as without the flag (exit `2`).
- `--require-seal` — **there must be a seal.** Refuses a capsule that carries no `.seal` (exit `2`, no file written). **Off by
  default:** an unsealed capsule still exports, and so does one whose `.seal` was deleted unless the
  NovaSeal log records its run. A [removed seal](architecture/sealing-and-verification.md#a-removed-seal)
  of that kind, like a `.seal` that fails
  verification, is refused with or without the flag. It does not make `nova verify` check the seal inside
  a bundle. The dashboard (`POST /api/evidence/{run_id}`), the evidence cart export and the server
  (`POST /v0/evidence`) take `"require_seal": true` in the request body and answer `409`.
- `--sigstore` — after building the bundle, publish the DSSE envelope to the Rekor
  transparency log. Requires `NOVA_REKOR_URL` env var; without it, prints a skip
  warning and exits 0. Network errors are warnings only (fail-open). With
  `NOVA_CAPTURE_LEVEL=air_gapped` it publishes only to a `NOVA_REKOR_URL` that plainly
  names an `http(s)` host outside the public Sigstore services. `sigstore.dev`,
  `sigstage.dev`, their subdomains and anything that cannot be parsed are refused; the
  command says so and exits 0. The air-gap check matches host names; an alias or IP
  pointing at public Sigstore is the operator's responsibility. The same holds for the Rekor publish of `nova seal approve` and
  `nova seal bypass`.
- `--timestamp / --no-timestamp` — request an RFC 3161 trusted timestamp from a TSA
  after assembling the DSSE envelope ([ADR-0030](./decisions.md)); the TimeStampResp is
  stored as `manifest.dsse.tsr` inside the bundle. **Opt-in** (default `--no-timestamp`);
  a TSA failure fails the export unless `--timestamp-optional` is also passed.
- `--timestamp-url URL` — TSA to use. Precedence: this flag, then `evidence.tsa_url` in
  `$NOVAFABRIC_HOME/config.yaml`, then `NOVAFABRIC_TSA_URL`, then `https://freetsa.org/tsr`.
  Only contacted when `--timestamp` is set. A `config.yaml` that exists but cannot be read
  (not YAML, unreadable, `evidence` not a mapping, `tsa_url` not a non-empty string) stops the
  export with exit `1` before anything is written, unless this flag names the TSA;
  `--timestamp-optional` does not cover it. Before this fix such a file was skipped silently
  and the request went to the next TSA in the list.
- `--timestamp-optional` — if the TSA is unreachable or refuses, log a warning and still
  write the bundle; the reason is recorded in `manifest.json` as `timestamp_failure_reason`.
- `--with-custody` (experimental, ADR-0095) — embed the FRE-902(14) court-admissibility
  blocks (`chain_of_custody` + `self_authentication`, additive optional `$defs` on
  `evidence-bundle.schema.json`) in the bundle manifest, built from the hash-chained
  audit log + capsule Merkle root. Invariant I3: unwitnessed fields are `null` +
  `operator_declared`, never fabricated.
- `--custodian ID` — custodian identity recorded in the custody block (used with
  `--with-custody`).
- `--custodian-provenance {novaseal-identity|oidc|operator_declared}` — provenance of the
  custodian identity; only `novaseal-identity`/`oidc` can make a bundle
  `self-authenticating` (used with `--with-custody`). Any other value is a usage error
  (exit `2`, nothing written); before this fix it ended in a traceback.
- `--dsse` (experimental, NF-029/[ADR-0096](./decisions.md)) —
  also emit a **standard DSSE outer envelope** wrapping the final bundle manifest, written to
  `<bundle>.dsse.json` (payloadType `application/vnd.novafabric.bundle+json`, signed with the
  same `--key`). The manifest chains custody over every artifact via their sha256 +
  `manifest_hash`, so the envelope transitively covers the whole bundle. Verify it with
  `nova verify-envelope` or stock `cosign verify-blob-attestation`. **Opt-in:** without this flag
  the bundle output is byte-for-byte unchanged. Emitted after any `--timestamp` rewrite, so it
  wraps the final canonical manifest.

When the capsule has an `energy-receipts.jsonl` stream, a signed `PREDICATE_ENERGY` energy
attestation is added to the bundle automatically (experimental, ADR-0093).

A capsule that contains a **symbolic link** is refused (exit 1, nothing written): the
export never follows a link, because it would copy the link's target — any file you can
read — into the signed bundle, past redaction. The error lists each link and whether it
points outside the capsule, inside it, or nowhere. Replace links with regular files or
remove them. The capsule path you pass may itself be a link.

Generate a fresh keypair from Python:

```python
from pathlib import Path
from novafabric.evidence.signing import generate_keypair
generate_keypair(Path("./keys"))    # writes ed25519.pem + ed25519.pub.pem
```

Bundle layout:

```
evidence.zip
├── manifest.json                       # index + manifest_hash
├── run-capsule/                        # byte-identical capsule copy
├── lineage-subgraph/edges.jsonl        # lineage for this run
├── attestations/                       # in-toto Statement v1, DSSE-enveloped
│   ├── run.intoto.json
│   ├── redaction.intoto.json
│   └── lineage.intoto.json
├── signatures/                         # raw signature + public key per envelope
│   ├── *.sig    (raw ed25519 signature bytes)
│   └── *.cert   (PEM public key)
├── schemas/                            # every packaged *.schema.json vendored (21 today)
└── README.md                           # human-readable verification recipe
```

`sha256sum` and an ed25519 verifier check the listed files' digests and the signatures. They do not
show that no file was added or that the manifest is unedited: `nova verify bundle.zip` does (so does
the bundle's full recipe, which needs some code), and `nova verify` on the unzipped `run-capsule/`
checks the capsule's own seal. The vendored
schemas make the bundle a time capsule — verification works in 2031 against the
same schemas the bundle was built with.

---

### nova export --html \<capsule-dir\>

**experimental** — Shareable single-file offline capsule viewer (ADR-0140).
Renders one capsule's non-sensitive summary as exactly **one** self-contained
HTML file — inline CSS, no JavaScript, zero external requests — that a
recipient with no NovaFabric install and no server opens in any browser from
`file://` (email it, attach it to a ticket, carry it on a USB stick).

```bash
nova export --html ~/.novafabric/capsules/01HX.../
nova export --html ~/.novafabric/capsules/01HX.../ -o run.html --title "Nightly agent run"
```

Options:
- `--html` — select the single-file HTML renderer (required; the only renderer in v0)
- `--output, -o PATH` — output HTML file path (default: `<capsule_dir>.html` next to the capsule dir)
- `--title STR` — optional page title override

A link, FIFO or device inside the capsule is never followed. A section file that is one
(`model-calls.jsonl`, `tool-calls.jsonl`, `scores.jsonl`, `lineage.jsonl`) is skipped with a
warning, printed and recorded in the page notes; a `capsule.yaml` that is one refuses the export
(exit 2, nothing written). The capsule directory you name may itself be a link.

The page shows the capsule header (run id, capture mode, run window, agent
identity and capsule hash when the capsule carries them), model calls (model,
tokens, latency, status), tool calls (tool, `mutation_class`, status,
duration), eval scores from `scores.jsonl`, and lineage references from
`lineage.jsonl`. A score that a later correction `supersedes` is not shown. A
lineage endpoint is shown as its node reference only (a run id,
`registry:asset_ref` or `artifact:<run_id>:<path>`), or `<kind>:unknown` when it
has none. The underlying `CapsuleView` summary JSON
(`schemas/capsule-view.schema.json`) is embedded inline in a
`<script type="application/json" id="capsule-view-data">` block for
View-Source inspection.

Guarantees and limits:

- **Projection only.** The summary contains only fields the capsule already
  exposes — never tool arguments/results or message bodies, and it never adds
  content the capsule does not carry.
- **Redaction is inviolable.** The exporter reads the already-redacted capsule;
  redaction markers (`[REDACTED:…]`) render verbatim and there is no un-redact
  flag (ADR-0009).
- **A human view, not a verifier.** The page states plainly that real
  verification is `nova verify` (or the signed Evidence Bundle from
  `nova export-evidence`, which this command complements, never replaces).
- **Read-only and non-blocking.** Unreadable sections are skipped with a
  warning; the file is still produced and shows them as "not read", not "none
  recorded". A missing or unreadable `capsule.yaml` writes nothing and exits 1.
- **Planned (not yet implemented):** `--include-verification` (rendered
  seal/signature status panel) and `--graph` (inlined Sigma.js lineage view) —
  ADR-0140 P3/P4.

Exit codes: `0` (file written), `1` (capsule not found), `2` (`--html` not passed).

---

### nova evidence (experimental, v0.50.0, ADR-0087)

Audit-grade evidence operations beyond the signed bundle: completeness
assertion, criterion→evidence bindings, and re-performance attestation.
All three are additive and optional — pre-existing bundles still verify.

```bash
# What does this capsule claim to contain? (per-stream counts, drop counters,
# capture level, time window, active hooks)
nova evidence completeness <run-id-or-capsule-path>
nova evidence completeness <capsule> --key ed25519.pem -o completeness.intoto.json
nova evidence completeness <capsule> --coverage   # experimental, unsigned

# Bind audit-profile controls to the capsule facts that evidence them
nova evidence bind <capsule> --profile eu-ai-act-high-risk
nova evidence bind <capsule> --profile gdpr --key ed25519.pem

# Replay the run and emit a DSSE-signed re-performance attestation
nova evidence attest-replay <capsule> --key ed25519.pem --mode mocked

# Also emit a signed determinism certificate (ReplayAttestation, ADR-0094 B)
# and anchor the attestation digest into the capsule's accountability ledger
nova evidence attest-replay <capsule> --key ed25519.pem --mode exact --certify --anchor
```

**What the completeness assertion does and does not say.** `capture_level` is
the level `capsule.yaml` records (an import records it under `metadata`), and
`unknown` when it records none. `dropped_counts`
comes from the capsule's `capture-health.json`. An empty map means no drop was
*counted*, not that nothing was lost. It stays empty when:

- the workload process was killed before it handed its counts to `nova capture`;
- an action happened that no capture hook observed;
- the capsule was written in-process (`@agent` or a framework adapter), which
  writes no health report even when a record is lost.

A `capture-health.json` that is present but is not a drop report makes the
command fail (exit 2) rather than assert no drops. `event_counts` covers every
JSONL stream capture writes, and counts lines, not logical calls. `nova verify`
checks that sealed bytes are unchanged; it does not check completeness.

**Coverage report** (`--coverage`, experimental). Prints JSON with
`capture_mode`, `capture_level` and one entry per stream, each with a `state`:

- `observed` — the stream has records and nothing shows a loss;
- `missing` — a counted drop, an emitter that never started, an unreadable line,
  or fewer records than `capsule.yaml` counts;
- `unsupported` — this version does not capture the stream and the capsule has none;
- `unknown` — no records and no sign of loss. It does not mean nothing happened.

No state means "complete", and no percentage is given. `missing` is a lower
bound. `expected` is the manifest's own count (model and tool calls) and is
`null` otherwise: there is no denominator. For an OTLP import, `import_spans`
gives the spans `seen`, `ingested` and `skipped` as the importer recorded them;
spans that never reached the importer are not in `seen`. The report is not signed
(`--coverage` with `--key` exits 2), and it does not query MLflow or any other
platform.

Options:
- `--key PATH` — unencrypted PEM-encoded ed25519 private key; when given, output is a DSSE-signed in-toto envelope (predicate types `novafabric.io/{completeness,criterion-binding,reperformance}/v0`). `attest-replay` always requires it. A passphrase-protected key is refused with exit 1 and a "passphrase-protected" message, as is every other command's `--key`; there is no passphrase option.
- `--coverage` — `completeness` only, experimental: print the coverage report above instead of the assertion.
- `--profile ID|PATH` — audit profile (`eu-ai-act-high-risk`, `gdpr`, `iso42001`, `nist-ai-rmf`, `scientific-reproducibility`, `soc2-type2`, or a YAML path).
- `--mode {mocked,forensic,semantic,exact}` — replay mode for `attest-replay` (default `mocked`); the verdict is recorded separately from the mode: `semantic-match` or `mismatch` when a `mocked` replay's fidelity check compared the replay with the recording, `not-compared` when nothing was compared (`exact`, `forensic`, `semantic`, `intervention`, or a `mocked` replay whose comparison did not complete); records signed earlier may carry `exact`. Exit 2 on `mismatch`. `--mode exact` re-executes nothing: it records whether the recorded run meets the exact-replay preconditions (`exact_eligible`) and compares no output. An ineligible or unassessed run is refused with exit 1 and nothing is signed (`NotAttestableError`). In `mocked` mode a capsule whose seal does not verify is not replayed, and nothing is signed (ADR-0332, experimental).
- `--certify` — (experimental, ADR-0094 B) after the re-performance attestation, also emit a DSSE-signed determinism certificate (`ReplayAttestation`, predicate `novafabric.io/replay-attestation/v0`) to `replay-attestation-<capsule>.intoto.json`. `determinism_class` is `BIT_EXACT`, `BOUNDED_EQUIVALENT` or `NON_DETERMINISTIC` (no determinism guarantee established; not a finding that the run is nondeterministic). This command measures no digest pair or metric against the original run, so the certificate it signs is `NON_DETERMINISTIC` with the reasons recorded. `BIT_EXACT` needs a `comparison` block that the signer re-derives from the original capsule and the replay capsule of a re-executing replay, and refuses if they do not produce it. The comparison covers the exit code, the output streams and the recorded model-call, tool-call and file-effect files (exact bytes) of two capsules whose seals verify, and needs recorded output on at least one side; it covers only what the capsules record. A `match` of `exact` or `semantic-match` is signed only with its comparison. `BOUNDED_EQUIVALENT` is not issued because no replay mode measures a metric the signer can re-derive. Certificates signed earlier verify as before. The pins (`model-calls.jsonl` `gen_ai.*` + `env.lock`) are recorded for every certificate; a missing seed/model digest/temperature on **any** logical model call (the seed, `sha256:` digest and temperature are reported only when every call carries the same one; calls pinned to different digests, seeds or temperatures count as unpinned) also precludes `BIT_EXACT`. The reported top_p is the first logical call's, and a `NaN` or infinite temperature or top_p is left out rather than signed. When a ledger checkpoint exists (or `--anchor` is given) the certificate back-links via `ledger_ref`; on a sealed capsule, an existing checkpoint is cited only if the seal covers it.
- `--anchor` — (experimental, ADR-0094 A) append the attestation digest to `<capsule>/attestations.jsonl` as a line signed with `--key` and seal it via the accountability-ledger path (per-stream sidecar hash chains + a signed checkpoint with a local finalize anchor), making the attestation tamper-evident. Verify with `nova ledger verify`. Existing `.jsonl` evidence streams are never modified.
- `--root-pubkey PEM` — **experimental**, `attest-replay` with `--anchor` only: as for [`nova ledger anchor`](#nova-ledger-anchor); needed once the signing key has been rotated, and `--key` must then be the current key. A key that was [rotated away](#ledger-key-rotation) is refused with or without this option.
- `--output, -o PATH` — output file.
- `--output-dir PATH` — `attest-replay` only: base directory for the replay it performs (default: `$NOVAFABRIC_HOME/replays`).

`--certify` and `--anchor` add output; the verdict and the exit code (2 on `mismatch`, which includes a `mocked` replay whose fidelity comparison diverged) follow the rules above. A verifier that does not know a `match` value or an optional field of these records (`not-compared`, `fidelity`, `comparison`) should read it as "no comparison was recorded", not as a match.

**Where a replay claim is checked today.** The signer (`attest_replay`, `sign_reperformance`) and the
verdict classifier (`verdict_for`) refuse a `match` or a determinism class the recorded comparison
does not back; the safety-case compiler counts a replay attestation only under the same rule, and
`nova safety-case verify` re-judges a stored claim by that rule from the attestation file's content
(it does not check the attestation's signature; the compiler does, with `--replay-pubkey`); the policy engine used when no `opa` is installed denies the
`replay_attestation` action; and `/api/policy/check` refuses verification facts typed into the
request for it (422). The packaged `replay_attestation` Rego gate, its input builder
(`build_replay_gate_input`) and the maker-checker approval exception it reports are **planned**: they
exist as a library policy with tests, and no CLI command or server route calls them.

**A sealed capsule is attested only when its seal covers every file (works today).**
`completeness --key`, `bind --key`, `attest-replay` and `bind-custody` (with or without `--key`)
apply the exporters' `--strict` rule, with no flag to relax it: a file added after sealing, or a
seal made before per-file digests, exits 1 with `files-not-covered`, and nothing is replayed,
signed or written. A seal that fails verification exits 2, and a never-sealed capsule is attested
as before. The unsigned `completeness` and `bind` reports are still written. Added files include
derived ones, with one exception: the files anchoring writes (`attestations.jsonl`,
`.ledger/checkpoint.json` and `.ledger/<stream>.chain.json` for each `.jsonl` stream in the
capsule) do not cause a refusal. Added after sealing, they are never evidence: not counted or
cited, left out of the custody hash, and not back-linked by `ledger_ref`. Any other file in
`.ledger/` is refused. The exporters' `--strict` and `nova verify --strict` have no such
exception. `nova ledger anchor` applies the same rule. `attestations.jsonl` is written after
sealing, so each of its lines is signed and an anchor chains only lines the anchoring key signed
for this capsule (see `nova ledger anchor`).

A signed `bind --key` statement's subject is the digest of `capsule.yaml`. With no
`capsule.yaml` nothing is signed ("capsule.yaml missing: nothing to bind"), never a digest
of empty bytes. In the Python API, `verify_binding()` returns False for a `satisfied` or
`partial` binding that lists no evidence refs (works today).
`bind` hashes only regular files inside the capsule. A link, FIFO or unreadable file where an
evidence stream belongs is refused with "Capsule file refused: …" and exit 1, and nothing is
written (works today).

A signed attestation binds the capsule's `capsule.yaml`. When that file is absent or empty,
`completeness --key` and `attest-replay` exit 1 with `capsule.yaml missing: nothing to bind` and
write no attestation. An older envelope whose capsule digest is that of empty input is still
readable, but `nova verify-envelope` reports it as failed.

`bind` cites a seal only when it verifies. A capsule whose `.seal` exists but fails (edited
after sealing, a damaged or substituted seal, a linked or non-directory `.seal`) gets an
additive, optional `findings: [{code: "seal_invalid", message}]` on each binding whose control
asks for seal evidence, and `nova evidence bind` prints a finding line; a capsule that was
never sealed gets no finding (the binding is just unsatisfied for that evidence). A binding
with no finding serialises exactly as before. A seal that **verifies** but does not name some
or all of the capsule's evidence streams (the same stream set knowledge-graph ingest reads) gets
a second, non-blocking code, `seal_unbound` (works today), on the same bindings: the seal is
still cited, the finding only says an edit to those streams would not be detected by the seal
(it does not say the capsule was edited), and `nova evidence bind` prints it as a `Notice`, not
an error line; the exit code is unchanged (`bind --key` can instead refuse, under the coverage
rule above). The same finding is carried by
`POST /api/evidence/{run_id}/bind`. A valid seal means the bytes it names are unchanged since
sealing, not who signed them (a capsule re-sealed with another key also verifies, and the signer is never
anchored here).

#### nova evidence runai (experimental)

```text
nova evidence runai import --workloads FILE --audit FILE --source-version VER \
    --cluster-id ID --project-id ID --workload-id ID --audit-entity-type TYPE \
    --key KEY.pem -o STATEMENT [--collected-at WHEN] [--capsule DIR]
nova evidence runai verify STATEMENT [--pubkey PUB.pem] [--workloads FILE] [--audit FILE] \
    [--capsule DIR] [--bundle BUNDLE.zip]
```

Offline only. `nova evidence runai import` signs a derived statement about one workload from saved
Run:ai workload and audit JSON exports; `nova evidence runai verify` checks it against the same
files and a public key you trust. `--capsule` on import names a Run Capsule in the statement (you
state the link); a bound statement then needs `--capsule` or `--bundle` to verify as `PASS`.
Options, linking rules, exit codes (0 `PASS`, 1 `INVALID`,
2 unusable input, 3 `UNKNOWN`) and limits: [Run:ai offline evidence](ops/runai-offline-evidence.md).

---

### nova verify \<capsule\>

Verify a capsule's cryptographic seal — and that the capsule on disk is the one that was
sealed. Needs **only the capsule**: no NovaSeal configuration and no Merkle log are
required, so an independent auditor can verify on a fresh machine; a configured
`novaseal.yaml` adds a check against the sealer's own log. **experimental** —
shipped v0.10; see [v0.10.0 release notes](releases/v0.10.0.md).

```bash
nova verify ~/.novafabric/capsules/01HXAY7M5JZ8R7K4P9DPBYK2WX/
nova verify <capsule> --seal-config ~/.novafabric/novaseal.yaml
NOVAFABRIC_SEAL_CONFIG=./novaseal.yaml nova verify <capsule>
```

Checks (all must pass for exit 0; a check that could not run is printed `⊘ … NOT CHECKED/NOT PRESENT` and does not fail):

| Check | What is verified |
|---|---|
| Signature | DSSE envelope signature — ECDSA P-256 against the certificate embedded in the envelope |
| Signer identity | Not a pass/fail check: the **trust level** this verifier established for the signer (ADR-0301) — `SELF-ASSERTED local key` (`identity_trust=self-asserted`: the holder of the key signed; nothing you trust vouches for the certificate), `LOCAL CA PINNED` (`--ca-bundle` validated the chain to a `nova seal init` local CA), `CA-ANCHORED` (`--ca-bundle` validated the chain to another CA) or `NONE` (no valid signature). An unanchored certificate's subject is printed as an *unverified claim* |
| Timestamp | RFC 3161 token, offline: the token covers SHA-256 of the whole DSSE envelope (signature included — the token is computed over the signature, so it is outside it by design, ADR-0030). Checked positionally: TSTInfo `messageImprint` equals that hash, `messageDigest` equals the hash of the TSTInfo, the CMS signature verifies under the embedded TSA certificate bound by ESSCertID. A response with no TSA-signed token fails. *Who* the TSA is needs `--tsa-ca-bundle` (below): without it a verified token prints `⚠ Timestamp (RFC 3161): UNANCHORED` with the `genTime` and TSA name it *claims* (`timestamp_trust=unanchored`) — anyone can mint a TSA certificate and sign any time, so this is integrity, not trusted time. It does not change the exit code unless `--strict`; `OK` is printed only for an anchored token (`timestamp_trust=anchored`). A token the strict parser cannot read (BER encoding) is reported `structural check only` and must still prove the same three bindings; one whose TSA signature cannot be extracted or verified **fails** |
| Merkle log | `log-entry.json`'s entry must hash to its `leaf_hash` and name the signed payload's capsule id; then inclusion is checked by every means available — the **inclusion proof carried in `log-entry.json`** (seals from v0.103) must recompute the recorded `root_hash`, and when the local (sealer's) log holds the entry it must sit at the recorded index under the log's root (a manifest sealed twice verifies at each of its indexes). When the configured log holds other seals by the same signer it is the sealer's log (whatever its root version — `root_version` is a field of `log-entry.json`, which the capsule's writer controls, so it never decides this). An entry **missing** from the sealer's log of the record's root version fails, carried proof or not, and so does a record claiming a newer root version than the sealer's log (a v2 record against a v1 log). A v1 capsule on a host whose sealer's log is v2 (the ADR-0313 migration) is checked against the retired logs listed in `previous_merkle_dbs`; without them it keeps its carried-proof result but prints `⚠ Sealer's log: UNVERIFIED` (`sealer_log=unverifiable-other-version`), because a genuine pre-migration capsule and a key holder's forgery claiming v1 look the same there; a capsule sealed elsewhere with a shared key is verified with that host's log, or with a `--seal-config` whose `merkle_db` does not exist. A log of another signer, a fresh log, or no log keeps the carried-proof result. A capsule with neither (sealed by ≤ v0.102.x, verified away from the sealer's log) prints `⊘ Merkle log inclusion: NOT CHECKED — log not available` and does **not** fail. The carried proof's tree head is not independently anchored (not signed or witnessed) |
| Manifest binding | the manifest the capsule was sealed with (`capsule.yaml`; the signed payload names it as `_novaseal.manifest`, and any seal carrying `evidence_digests` implies it) exists and matches the signed DSSE payload, and `capsule_id` is recomputed from that payload rather than read from `log-entry.json` (ADR-0251). A deleted or renamed sealed manifest **fails**; so does any other manifest-named file (`capsule.yaml`, `capsule.json`) the seal does not cover that differs from the payload — readers accept `capsule.json` as a manifest. Only a seal that names no manifest (made before `evidence_digests`) prints `NOT PRESENT` for a missing one |
| Evidence binding | every file listed in the manifest's `evidence_digests` still hashes to the value that was signed (ADR-0251). A file a signed `*_ref` field names but that was added after sealing **fails**; other post-seal files (`c2pa-manifest.json`, …) are printed as `not covered by the seal` and do not fail |

**Completeness is not checked** (the `Completeness: UNKNOWN` line, `completeness: "not_checked"`
with `--json`): a valid seal does not show that every event of the run was recorded.

The first three prove *a* manifest was signed by *a* key at *a* time. The last two prove
that manifest describes **this** directory. Without them, editing a recorded token count
in `model-calls.jsonl` — or the `status` field in `capsule.yaml` itself — left all three
original checks green.

Options:
- `--seal-config PATH` — path to `novaseal.yaml` (default: `$NOVAFABRIC_HOME/novaseal.yaml`, i.e. `~/.novafabric/novaseal.yaml` only when `NOVAFABRIC_HOME` is unset; env: `NOVAFABRIC_SEAL_CONFIG`)
- `--json` — **experimental** (ADR-0301). Print one JSON object instead of the text report; exit code unchanged. Capsule directories and Evidence Bundle ZIPs, local backend only (otherwise exit 2; see the Evidence Bundle ZIP paragraph for a bundle's fields, and `--ca-bundle`/`--seal-config` with a bundle are refused). Capsule fields: `valid`, `sealed`, `signature_ok`, `pae_encoding`, `timestamp_ok` (`null` when the capsule carries no RFC 3161 token), `timestamp_present`, `timestamp_strict`, `log_integrity_ok`, `log_inclusion`, `log_notes`, `capsule_binding_ok`, `capsule_id_ok`, `ca_chain_checked`, `ca_chain_ok` (`null` when no CA bundle was used), additive: `ca_chain_validated_at` (the trusted timestamp's genTime the chain was validated at; `null` means verification time, ADR-0327), `manifest_file`, `unsealed_manifests`, `unsealed_refs`, `binding_errors` (why the capsule binding failed), `tsa_chain_checked`, `tsa_chain_ok`, `identity_trust` (`none` · `self-asserted` · `local-ca-pinned` · `ca-anchored`), `identity_statement`, `signer_subject`, `local_seal_identity`, `signing_intent`, `errors`; additive (ADR-0297 Amendment 2): `timestamp_trust` (`anchored` · `unanchored` · `absent` · `invalid` — only `anchored` is trusted time; `timestamp_ok` stays token integrity), `timestamp_gen_time` and `tsa_subject` (the token's own claims, unverified unless anchored), `sealer_log` (`entry-found` · `missing` · `unverifiable-other-version` · `not-sealer-log` · `no-log` · `not-consulted`), `unanchored_claims`, `strict`; additive: `capture_tampered` (`null`, or the signed manifest's `metadata.capture_tampered` — the recorded workload replaced capsule paths with links or special files during capture; such a capsule is never `valid`, exit 1); additive: `first_divergence` (`null`, or the first modified/missing evidence file — file granularity, or the record index when records were only appended, see *First divergence* below); additive: `completeness` (always `not_checked`: a seal does not show that every event was recorded); additive: `capture_incomplete` (`true` on a capsule whose capture stopped part way, sealed or not — see below; absent otherwise; such a capsule is never `valid`); additive: `not_covered_by_seal` (the capsule-relative paths of the files the text report calls `not covered by the seal`, all of them; `[]` when every file is covered; `null` when the per-file check did not run: an unsealed capsule, a capsule sealed before `evidence_digests`, or an envelope that does not decode). These files never fail the capsule, so read this field, not `valid`, to know whether something was added
- `--strict` — **experimental**. Also exit 1 when a passing check rests on a claim no anchor you trust vouches for, listed in `unanchored_claims`: `identity-self-asserted` (no `--ca-bundle`), `timestamp-unanchored` (a token without `--tsa-ca-bundle` / `tsa_ca_certs`), `log-head-unanchored` (inclusion shown only by the carried proof), `log-inclusion-not-checked`, `sealer-log-other-version`, `files-not-covered` (the capsule holds a file the seal does not cover, or the seal names no files, as before `evidence_digests`). A pass needs a CA-validated signer, a TSA-anchored timestamp or none, the entry found in the sealer's log, and every file covered. Plain `nova verify` lists uncovered files and still exits 0. Anything under `.seal/` other than `manifest.dsse`, `manifest.dsse.tsr` and `log-entry.json` counts as uncovered. Capsule directories with the local backend only (otherwise exit 2), plus `export-manifest.json`, where it exits 1 when a member holds anything its seal does not cover or carries `capture_incomplete` or `capture_tampered`. Not an evidence failure: no seal-verify alert is raised
- <a id="ledger-attachment"></a>`--ledger-pubkey PEM` — **experimental**, only with `--strict`. The ed25519 public key of the accountability-ledger signer. `.ledger/` (written by [`nova ledger anchor`](#nova-ledger-anchor) after sealing) is then listed as a `verified post-seal attachment` instead of under `not covered by the seal`, but only when all of these hold: the capsule verifies; the checkpoint's `io.novafabric.seal_capsule_id` is the id of the capsule's current seal; the checkpoint's signature verifies with this key; every file under `.ledger/` is the checkpoint or a chain file it names; and `nova ledger verify` passes with every chain file byte-for-byte as anchored. Otherwise (a copied ledger, another key, an added or edited file, a checkpoint without a seal id) the report and exit code are those of `--strict` without the option. Other uncovered files are still listed and still exit 1, including an `attestations.jsonl` added after sealing. With `--json`, adds `verified_post_seal_attachments` (the paths, `[]` when nothing qualified) and leaves them out of `not_covered_by_seal`; the field is absent without the option and on an unsealed capsule. It is not a statement about the `signature`, `merkle` and `anchor` blocks of `checkpoint.json`, which the checkpoint's signature does not cover. A key that cannot be read or is not an ed25519 public key, the option without `--strict`, or the option on anything but a capsule directory with the local backend exits 2.
- `--backend [local|sigstore]` — verification backend (default: `local`). Use `sigstore` to verify a Sigstore bundle stored alongside the capsule; requires `pip install novafabric[sigstore]`. The signature is checked over the capsule's `manifest.json`, else `capsule.json`, else `capsule.yaml` — the same file `nova serve`'s `POST /api/seal/sigstore/sign` signs (that route no longer accepts caller-supplied `manifest_json`). It fetches the current Sigstore trust root; if that fails it uses the one cached by an earlier run and says so. With neither it prints `NOT CHECKED` and exits `3`: the signature was not judged (exit `1` means it was judged and rejected). With `NOVA_CAPTURE_LEVEL=air_gapped` nothing is fetched: only a cached root is used
- `--capsule-id TEXT` — capsule ID for Sigstore bundle lookup (required when `--backend sigstore`)
- `--home PATH` — `NOVAFABRIC_HOME` override (used for Sigstore bundle path)
- `--ca-bundle PATH` — **experimental** (ADR-0055). Operator CA bundle (concatenated PEM). Adds a `Signer certificate chain (CA bundle)` check: the certificate embedded in the DSSE envelope must chain — RFC 5280 path validation via `cryptography`'s `x509.verification`, offline, validity checked at the current time — to a certificate in the bundle. Every bundle certificate is a trust anchor; the envelope carries only the leaf, so include the issuing intermediate in the bundle. No OCSP; offline CRL revocation checking is opt-in via `--crl-dir` (below). Overrides the optional `ca_bundle` key in `novaseal.yaml`; when neither is set, the check is skipped and output is unchanged. Local backend only. Fails closed (exit 1) on an unreadable/malformed bundle, a bare-key envelope, or a chain that does not reach an anchor.
- `--crl-dir DIR` — **experimental** (ADR-0070 §3, ADR-0055 OQ-55-3). Directory of CRLs (DER or PEM) an operator syncs locally; **never fetched**. Every certificate of the validated signer chain below a self-signed root (leaf, intermediates — including a bundled intermediate, checked against its root's CRL) is checked against the CRL issued by its issuer, authenticated with the issuer's key. Per-certificate lines are printed under `Revocation (CRL, offline, soft-fail|strict)`: `GOOD`, `REVOKED` (with reason/date — always exit 1), or `WARNING no_crl` / `stale` / `invalid_crl` (forged or unsigned CRL). Skipped files (non-CRL, oversize > 16 MiB, delta/indirect CRLs) are listed. More than 256 files fails closed. Requires `--ca-bundle` or `ca_bundle` in `novaseal.yaml` (otherwise exit 2); overrides `crl_dir` in `novaseal.yaml`.
- `--crl-strict` — with `--crl-dir`: a missing, stale or invalid CRL also fails (exit 1). Also enabled by `crl_strict: true` in `novaseal.yaml`.
- `--tsa-ca-bundle PATH` — **experimental** (ADR-0070 §1). Operator TSA CA bundle (concatenated PEM). When the capsule's `.seal/manifest.dsse.tsr` (or an Evidence Bundle ZIP's `manifest.dsse.tsr`) holds an RFC 3161 token, adds a `TSA certificate chain (RFC 3161, TSA CA bundle)` check, fully offline and fail-closed: the CMS signature over the signed attributes verifies under the TSA signer certificate, `messageDigest` matches the `TSTInfo`, the `signingCertificate`/`signingCertificateV2` (ESSCertID) hash binds that certificate, the certificate's `extendedKeyUsage` is **critical** and only `id-kp-timeStamping`, the message imprint equals SHA-256 of the DSSE envelope (ZIP: of `attestations/run.intoto.json`), and the certificate chains to the bundle **at the token's genTime** (depth ≤ 10). `--crl-dir` / `--crl-strict` also revocation-check this chain as of genTime, with CRL freshness judged at verification time so a CRL synced today works under `--crl-strict`; `keyCompromise`/`cACompromise` entries (or an `invalidityDate` ≤ genTime) revoke even when dated after genTime (and `--crl-dir` is then accepted without `--ca-bundle`). Overrides `tsa_ca_certs` in `novaseal.yaml`; when neither is set the check is skipped and output is unchanged. With TSA anchors set, a missing or empty token **fails** (exit 1) — the `.tsr` is not covered by the DSSE signature, so a deleted token must not pass. The message imprint's hash algorithm must be SHA-256. RSASSA-PSS and SHA-1 message digests are rejected.

`novaseal.yaml` keys used by verification: `merkle_db` (the sealer's log, opened only if it exists), `previous_merkle_dbs` (this host's retired logs, e.g. the v1 log before an ADR-0313 migration; verify-only, a listed file that does not exist is a config error), `ca_bundle`, `crl_dir` / `crl_strict`, `tsa_ca_certs`. There is no built-in default TSA trust bundle; `tsa_url` anchors nothing.

- `--public-key PATH` — PEM-encoded Ed25519 public key. For an Evidence Bundle ZIP, every attestation must be signed with this key; for an `export-manifest.json` (batch export) it is required.
- `--dest TEXT` — export-manifest verification only: read the exported member blobs from this destination instead of the manifest's recorded one.
- `--check-redaction FILE` — verify the NovaSeal seal of a `nova subject-proof` report instead of a capsule: `nova verify --check-redaction proof.seal.json proof.json`. The positional argument is the report JSON the seal must cover. Three checks: the DSSE signature verifies; the signed payload is exactly that report, sealed with intent `authored`, or `verified` as earlier releases wrote it (an edited report, or a seal over another document, fails); and the signer is reported as `SELF-ASSERTED` (any self-made key signs a valid envelope) unless `--ca-bundle` is given, which validates the signer chain (`--crl-dir`/`--crl-strict` apply) and fails when it does not reach the bundle. Any other option of `nova verify` is refused (exit 2), as are `--crl-dir`/`--crl-strict` without `--ca-bundle`. Exit `0` valid, `1` a missing seal or a failed check, `2` when the positional is a directory or does not exist. Cannot be combined with `--json`/`--strict` (exit 2). Releases up to v0.107.0 checked only the signature, under the envelope's own key, and ignored the positional.

**Evidence Bundle ZIP, `--json`.** `nova verify --json bundle.zip` prints one object with
`kind: "evidence_bundle"` and the same facts as the text report: `valid`, `bundle_id`,
`artifacts`, `artifacts_ok`, `complete`, `no_extras`, `modified`, `missing`, `unlisted`,
`duplicate_members`, `container_problems`, `manifest_hash_ok`, `attestations_checked`,
`bad_signatures`, `unsigned`, `bad_subjects`, `signature_errors`, `seal_notes` (what the run
statement records its capsule's seal not to cover), `members_signed`,
`unsigned_members`, `member_problems`, `signer_fingerprints`, `signer_pinned`,
`signer_trusted` (`null` without `--public-key`) and `timestamp` (`present`, `chain_checked`,
`chain_ok`). A bundle holding a capsule whose
[capture stopped part way](./architecture/run-capsule.md#if-a-capture-stops-part-way) adds
`capture_incomplete: true` and `errors` (one line per such capsule copy); both are absent
otherwise. A bundle that cannot be verified at all (not a ZIP, not found, an unreadable
`manifest.json`, an archive from a newer ZIP version) prints `valid: false`, `error` and
`member` (the entry the archive refused, or `null`) and exits 1; exit codes are the same as
without `--json`.

**Evidence Bundle ZIP.** `--ca-bundle`, `--crl-dir`/`--crl-strict` without
`--tsa-ca-bundle`, `--seal-config` and any `--backend` but `local` do not apply to a ZIP and
exit `2`: it has no signer chain check, reads no `novaseal.yaml` and has one backend.
`NOVAFABRIC_SEAL_CONFIG` set in the environment is not refused; it is not read for a ZIP.
`nova verify bundle.zip` runs the bundle's whole verification
recipe (`evidence/bundle_verify.py`): it recomputes `manifest_hash` and every artifact
digest, verifies each attestation's DSSE signature under the key in its `signatures[]`
entry (which must also match the detached `.sig`), and checks that each statement's subject
equals the manifest's `subject_hashes` (for the run statement, `capsule_hash`).
`manifest.json` is not signed, so the run subject is also recomputed from the bundle's own
`run-capsule/` copy and the lineage subject from its `edges.jsonl`; a capsule file edited or
added after export fails even when every digest and `manifest_hash` has been rewritten. The key
ships inside the bundle, so on its own a pass proves the bundle is internally consistent,
not who signed it: pass `--public-key` to pin the signer. Without it the output says
`signer not pinned`. Malformed or hostile manifests, envelopes and statements are reported
as failures, never raised. A ZIP holding two members with the same name fails: tools disagree
on which of the two they read. So does a manifest `subject.run_id` that differs from the
`run_id` the run statement signs (the manifest is only a label), and so does any run the
manifest claims that no verified run statement signs: a fabricated `subject` entry, a repeated
one, a `capsule_path_in_bundle` pointing at another run's copy, a top-level `run_id` that is
not a signed run, or the label of a run whose files and statements were stripped. A signed run
the manifest omits fails too. `manifest.json` is read with a 64 MiB bound, and an archive declaring more than 1 GiB uncompressed or
100,000 members is refused (exit 1) before anything is read, as `nova serve` does. There is no option
to raise either limit, and `nova export` has no size cap of its own, so a bundle written past them is
refused by `nova verify` at that cap. ZIP64 is decided together with the cap: the layout check accepts the
ZIP64 end records and member fields that Python's `zipfile` itself writes (more than 65,535 members, or a
member or offset past about 2 GiB), checks them against the archive's own values, and refuses any other extra
field; an archive with exactly 65,535 members passes. A bundle that needs ZIP64 member fields is past the 1 GiB
cap anyway. The browser verifier (`docs/browser-verifier/`) is stricter: it refuses every ZIP64 archive, and any
bundle over 256 MiB, as NOT VERIFIED; use `nova verify` for those. `--public-key` takes
one or more Ed25519 `PUBLIC KEY` PEM blocks; a file that holds none, or a block that is not an Ed25519
key, exits 1 with `cannot use --public-key`. `POST /api/evidence/{bundle_id}/verify` in `nova serve` runs
this same verifier, with the operator's trust list in place of `--public-key`.

**Every member is signed (works today; review r8).** A bundle carries a members statement,
`attestations/bundle.intoto.json`, signed by the same key: the SHA-256 of every member except
`manifest.json` and the statement's own three files, and the hash of the manifest's fields.
The check line `Every bundle member is covered by the signed members statement` fails on a
rewritten, added or removed member (`README.md`, a vendored schema, anything) or an edited
manifest field such as `verifier_instructions`, even with every digest and `manifest_hash`
rewritten; so does a bundle whose run statement names a members statement it no longer has.
A bundle exported before the statement existed passes only as
`PASSED — signed content only (N member(s) not covered by any signature)` and lists those
members (`README.md`, `schemas/`, `manifest.json`): treat them as unverified. `--public-key`
does not change that; it pins who signed, not what nobody signed.

**Exit codes**, for every form of `nova verify`:

| Exit | Meaning |
|---|---|
| `0` | Every check that ran passed. A check printed `NOT CHECKED` or `NOT PRESENT` does not fail (with `--strict` an unanchored claim does). |
| `1` | Verification failed: a check failed (capsule, Evidence Bundle ZIP, export manifest, `--check-redaction` or `--backend sigstore`); the capsule is unsealed, incomplete or not found; its seal was [removed without a record](architecture/sealing-and-verification.md#a-removed-seal) (`TAMPERED`); `--strict` met an unanchored claim; there is no Sigstore bundle or the `sigstore` extra is missing; `--backend sigstore` over a capsule whose seal fails or whose capture is incomplete or tampered, even with a good signature; `--backend` names no backend; a `--ca-bundle` cannot be read. |
| `2` | Nothing was verified because of how it was asked or what is on disk: an unknown or missing option or argument; `--strict` on a ZIP; `--json` on a file that is not a capsule directory or a bundle ZIP, or with `--check-redaction`, the sigstore backend, or `--ca-bundle`/`--seal-config` on a ZIP; `--ca-bundle`, `--seal-config`, a `--backend` other than `local`, or `--crl-dir`/`--crl-strict` without `--tsa-ca-bundle`, on a ZIP; `--crl-dir` without a CA bundle; `--ledger-pubkey` without `--strict`, on anything but a capsule directory, or with a key that cannot be used; `--check-redaction` given a directory or a missing file, or an option it does not read; on any path, an option that path would not read; a capsule file that is present but unusable (a link, a special file, over the loader's limits). |
| `3` | `--backend sigstore` only: `NOT CHECKED`. No Sigstore trust root could be fetched or read, so the signature was neither accepted nor rejected. |

**A capsule whose capture stopped part way** (**works today**) — the `nova capture` process
was killed, or a write failed with the disk full — has no `.seal/`, and no `capsule.yaml` or one
that still carries `metadata.capture_incomplete`. `nova verify` then prints
`✗ incomplete capsule: ...` (not the "sealing is opt-in" hint) and exits 1.
`nova capture` seals only a final manifest, but a capsule sealed some other way can carry the
marker: `nova verify` then prints the seal checks, `Capture finished: FAIL` and
`✗ incomplete capsule: ...`, and exits 1 however sound the seal is (**on `main`**; v0.122.0 and
earlier releases pass such a capsule). The exports judge the seal alone and still accept it;
`nova assure` reports it as incomplete. `nova verify bundle.zip` fails an Evidence Bundle that
holds such a capsule the same way, sealed or not (**on `main`**; v0.122.0 and earlier releases
pass it): it reads each capsule copy's `capsule.yaml` and signed manifest, prints
`Capture finished: FAIL` with one `✗ run-capsule/...: incomplete capsule: ...` line per copy,
and exits 1. A capture killed
while it writes `.seal/` leaves a complete manifest but a partial seal, which fails verification
(exit 1). See [If a capture stops part way](./architecture/run-capsule.md#if-a-capture-stops-part-way).

Example output (a capsule sealed after `nova seal init` — no TSA configured, so no
timestamp; abridged):

```
NovaSeal verification: 01HXAY7M5JZ8R7K4P9DPBYK2WX
  ✓ Signature (DSSE ECDSA P-256): OK
    Intent: authored
  ⊘ Timestamp (RFC 3161): NOT PRESENT (no tsa_url configured, or TSA unavailable) — no trusted time
  ✓ Merkle log inclusion: OK
  ✓ Manifest binding (capsule.yaml == signed payload): OK
  ✓ Evidence binding (per-file sha256): OK
  Signer identity: SELF-ASSERTED local key (identity_trust=self-asserted)
    proves the holder of this key signed; the key is not bound to any person, organisation or machine by anything you trust

signature_ok=True, timestamp_ok=None, log_integrity_ok=True, log_inclusion=local-log, ca_chain_ok=False, identity_trust=self-asserted, intent=authored
```

`timestamp_ok=None` means **absent**, not passed: until ADR-0301 this line printed
`timestamp_ok=True` for a capsule that carries no timestamp. A present token prints
`True` (verified) or `False` (failed). `ca_chain_ok` is `True` only when `--ca-bundle`
(or `ca_bundle`) validated the signer chain.

Example output (a modified capsule):

```
  ✓ Signature (DSSE ECDSA P-256): OK
  ✓ Timestamp (RFC 3161): OK
  ✓ Merkle log inclusion: OK
  ✓ Manifest binding (capsule.yaml == signed payload): OK
  ✗ Evidence binding (per-file sha256): FAIL
    modified: model-calls.jsonl
    First divergence: model-calls.jsonl (model_call records) modified after sealing
      record index not locatable: the seal holds one sha256 per file
```

**First divergence (works today, file granularity).** When the evidence binding fails, the
report names the first evidence file the seal no longer matches, and `--json` carries it as an
additive `first_divergence` (`null` when every digest held, or when the capsule was sealed
before `evidence_digests`):

```json
"first_divergence": {
  "path": "model-calls.jsonl", "stream": "model_calls", "event_type": "model_call",
  "index": null, "reason": "modified", "granularity": "file", "divergent_files": 1
}
```

The seal holds **one SHA-256 per file** (ADR-0251), so `nova verify` can prove *that*
`model-calls.jsonl` was edited but, for an edited, removed or reordered record, not *which
record*: `index` is `null` and `granularity` is `file`. Locating those would need per-record
digests in the seal, which captures do not write. `reason` is `modified` or `missing`.

**Appended records are located (experimental; new in v0.111.0).** When the signature verifies (and,
with `--ca-bundle`, the signer passes the chain check) and
the bytes up to a line boundary of an event stream still hash to the sealed SHA-256, those
bytes are the sealed file and the rest was added later. `index` is then the position of the
first appended record, counted from 0 over the non-blank lines **of that file** (not the
merged step that `nova diff` reports), `event_type` is its stream's type, `granularity` is
`record`, and `appended_records` (present only in this case) counts them:

```json
"first_divergence": {
  "path": "model-calls.jsonl", "stream": "model_calls", "event_type": "model_call",
  "index": 1, "reason": "modified", "granularity": "record", "divergent_files": 1,
  "appended_records": 2
}
```

The index describes the file named in `path` only; other divergent files are counted, not
located.
"First" is a fixed precedence, not a time order (the seal records none between files): the
capsule's event streams (`model-calls.jsonl`, `tool-calls.jsonl`, `trace.jsonl`,
`network_events.jsonl`, `file_events.jsonl`, `human_approvals.jsonl`, `assets.jsonl`, with
`event_type` set) before any other file (`event_type: null`), each group in path order;
`divergent_files` counts all of them. When `index` is `null`, `nova diff` against an
untampered copy can locate a changed model or tool call. Exit codes are unchanged. Evidence
Bundle ZIPs do not carry the field.

**Capsules sealed before `evidence_digests` shipped** print
`⊘ Evidence binding: NOT PRESENT (sealed before evidence_digests)` and still exit 0. They
are not invalid, they are unbound — and a check that did not run is never reported as OK.

**Files added after sealing** — `nova export-c2pa` writes `c2pa-manifest.json`, for
instance — are listed as `not covered by the seal` but never fail the capsule. Adding a
derived artifact next to a capsule is normal; failing on it would make the check unusable.
`nova verify --strict` and the commands that sign an attestation over a capsule do refuse such
a file. So no export adds one by default (works today): for a sealed capsule,
`export-aibom`, `export-hipaa-proof`, `export-c2pa`, `export-system-card`,
`lineage export-prov`, `aibom generate` and `energy attest` exit `2` and write nothing.
Name a path outside the capsule with `--output` (in place of `aibom generate`, use
`export-aibom --output`). An unsealed capsule gets the default file as before. An explicit
`--output` inside a sealed capsule still adds the file, with one warning on stderr that the seal
does not cover it; `--strict` then refuses it.
An output option (`--output`, `-o`, `--out`, `--report`, …) that names a file the seal covers is
refused on every command: exit `2`, nothing written (works today). The same holds for database
file options (`--db`, `--db-path`, `--alias-db`, `--queue-db`, `--path`, …). A directory that the
command fills with its own file names (`--output-dir`, `--dest`, `--session-dir`, `--home`, …, or
an output option that names an existing directory) is refused anywhere in a sealed capsule. A
server request that names such a path to write answers `409`. The Python writers that add to a
finished capsule (comments, dataset facets, lineage, asset consumption) raise
`SealedCapsuleError` for a file the seal covers. A `merkle_db` setting inside a sealed capsule, or
inside the capsule being sealed, is refused too: the capture stays unsealed and says why.

**A link or special file anywhere in the capsule fails it** (exit 1), whenever it was
planted, including after sealing: a symlink (to a file or a directory, dangling, or
pointing inside the capsule), a FIFO, a socket or a device, at any depth. NovaFabric
never writes one, so each was planted. Each is named in the report (`✗ No links or
special files in the capsule`, then one line per entry; the first 20, then a count) and,
with `--json`, under `special_entries` and in `errors`. Nothing is followed or opened, so
a FIFO cannot hang `nova verify`. A hard link is a regular file and is not reported.

Capsules produced without a NovaSeal config have no `.seal/` directory; `nova verify`
exits 1 with an informational message pointing at `nova seal init` (not an error —
unsigned capsules are valid; sealing is opt-in).

**Batch export manifests:** when the argument is an `export-manifest.json` file
(instead of a capsule directory), `nova verify` runs the offline batch-export
verification instead — DSSE ed25519 signature, batch digest, and every member's
bytes at the destination (`--public-key <pem>` required; optional `--dest` override).
A member holding files its seal does not cover is still `VALID` (its bytes are the ones exported),
and every such file is listed; `--strict` exits 1 on them.
Each member's `capture_incomplete` and `capture_tampered` flags are printed, with the number of
members that carry no seal; `--strict` also exits 1 on a capture flag, not on a missing seal alone.
See [`nova export-blob`](#nova-export-blob---dest-uri) (experimental, ADR-0141).

**Dashboard equivalent:** SealTab → Capsule Integrity Verify panel (run ID input + DSSE/TSA/Merkle result display). Runs → Integrity → **Verify seal** also lists every check above as its own row (passed / failed / not established / not applicable) with the reason, the files it looked at and the offline `nova verify` command for it (experimental, #271; see [Dashboard](dashboard.md)).

**NovaSeal configuration (`$NOVAFABRIC_HOME/novaseal.yaml`, default `~/.novafabric/novaseal.yaml`):**

```yaml
profile: local        # "local" | "aws_kms" | "azure_kv" | "gcp_kms"
key_path: ~/.novafabric/seal.key    # ECDSA P-256 PEM private key
cert_path: ~/.novafabric/seal.crt   # X.509 PEM certificate
tsa_url: https://freetsa.org/tsr    # opt-in, no default (ADR-0292); FreeTSA for dev, QTSP for EU regulated
merkle_db: ~/.novafabric/novaseal-merkle.db  # SQLite Merkle log (default)
```

Key environment variables: `NOVAFABRIC_SEAL_CONFIG` (path to yaml),
`NOVAFABRIC_SEAL_DB_PATH` (Merkle DB override). Full configuration reference
including Docker/SLURM patterns and path resolution order: see
[docs/novaseal-configuration.md](novaseal-configuration.md).

Generate a test key pair:

```bash
openssl ecparam -name prime256v1 -genkey -noout | \
  openssl pkcs8 -topk8 -nocrypt -out ~/.novafabric/seal.key
openssl req -new -x509 -key ~/.novafabric/seal.key -days 365 \
  -out ~/.novafabric/seal.crt -subj "/CN=NovaSeal-Local"
```

---

### nova verify-envelope \<envelope.json\> --key \<pem\>

Verify the Ed25519 signature on a **standard outer envelope** — a DSSE envelope produced
by NovaFabric's `envelopes/` emitters (Evidence Bundle wrap, in-toto capsule Statement, or
SLSA provenance). Gives the same verdict a third party gets from stock
`cosign verify-blob-attestation`, with no NovaFabric dependency on the verifier side.
**experimental** — NF-029/030/031, [ADR-0096](./decisions.md).

```bash
nova verify-envelope bundle.dsse.json --key seal.pub.pem      # public-key PEM
nova verify-envelope capsule.intoto.json --key seal.key       # private-key PEM also accepted
```

Options:
- `--key PATH` — PEM-encoded Ed25519 key (public or private; the public half is derived from a private PEM). **Required.**
- `--expected-key-id ID` — fail unless `--key` has this id, written `sha256:<64 hex digits>`.
  Get the id from the signer by a route that does not carry the envelope or the key; on the
  signing host, [`nova export-system-card --show-key-id`](#nova-export-system-card-capsule_dir)
  prints it.

**What a pass proves.** The envelope's signed content has not changed since it was signed with the
private half of `--key`. **Without `--expected-key-id` it does not say who holds that key:** a key
delivered together with the envelope proves only that the two belong together. With the option,
the key is also the one whose id you named, so the pass is as trustworthy as the route that gave
you the id. In neither case does it show that the content is true, when it was signed, or that
the key was not stolen or has not been retired.

The key id is the SHA-256 of the public key's PEM text, the value `export-system-card` writes in
its signature's `keyid`. The envelope's `keyid` field is not signed and is not what the option
compares. `nova backup verify --signer-key` uses a different fingerprint (over the DER bytes),
so the two values are not interchangeable.

Exit codes: `0` (signature verifies); `1` (key id mismatch, signature failure, tampered payload, a JSON file
that is not a well-formed envelope, or a `run-capsule/` statement whose capsule digest is that
of empty input); `2` (usage error: the envelope file is missing, unreadable or not JSON, the
key cannot be read or is not an Ed25519 key, or the expected key id is not well formed).

The empty-input case is a NovaFabric check on top of the signature: stock `cosign` verifies such
an envelope's signature, but the statement binds no `capsule.yaml`.

The envelope's inner artifact is carried verbatim as the DSSE `payload` (**wrap, don't
replace**) — the original bundle/statement bytes are never rewritten. This command checks the
outer signature only; use `nova verify` for a capsule's full NovaSeal seal (signature +
RFC 3161 timestamp + Merkle inclusion). `nova export-evidence --dsse` emits a bundle DSSE
envelope today; `nova promote direct --slsa-provenance` emits a DSSE-signed SLSA v1 provenance
statement for the promotion (add `--slsa-ml-profile` for the SLSA-for-ML profile with dataset
hashes, seeds, and the gating eval-verdict digest — experimental).

---

### nova incident (experimental, v0.50.0, ADR-0088)

First-class incident records with an EU AI Act Art. 73 deadline clock and
two export regimes (OECD AIM + NIS2). Self-contained: the record lives in
`$NOVAFABRIC_HOME/incidents.db` (override: `NOVAFABRIC_INCIDENTS_DB_PATH`).
Deadline outputs are operational aids, not legal advice.

```bash
nova incident open --title "Tool misuse in prod agent" \
  --classification unauthorized_tool_use --severity high \
  --occurred-at 2026-06-10T08:00:00+00:00 --aware-at 2026-06-11T09:30:00+00:00 \
  --run-id 01HX...

nova incident list                       # status + most-pressing deadline
nova incident status inc-0123abcd4567    # full record + Art. 73 deadline table
nova incident export inc-0123abcd4567 --format aim     # OECD AIM JSON
nova incident export inc-0123abcd4567 --format nis2    # NIS2 report from the stored record
nova incident export inc-0123abcd4567 --format aim --output aim.json
```

`export --output PATH` chooses the file (default: `incident-<id>-<format>.json`). If the
file cannot be written (missing parent directory, a directory at that path, no permission),
`export` exits 1 with `Error: cannot write …` and leaves the incident's status unchanged.

Notes:
- Deadlines anchor at `--aware-at` (fallback `--occurred-at`): 15 days standard (Art. 73(2)), 10 days death (Art. 73(4)), 2 days widespread infringement / critical infrastructure (Art. 73(3)). Classification keywords `death`, `widespread`, `critical_infrastructure` select the stricter clocks; an empty classification emits all candidates (fail-informative).
- Lifecycle is forward-only `open → reported → closed`; `export` transitions an open incident to `reported` (history actor `cli`); if someone else changed it meanwhile, the report is still written and the status is left as they set it. A wrongly-opened incident is closed, never deleted.
- `attestation_ref` can reference an ADR-0087 re-performance attestation (post-incident replay evidence).
- The export computes deadlines against the current UTC time. From Python, `build_aim_report`, `build_dora_report` and `build_nis2_report_from_incident` refuse a naive `now` with `ValueError`, like `DeadlineClock.compute`: a naive value is never read as the host's local time.

#### nova incident handover (experimental)

Sign which Evidence Bundles belong to an incident, so the person taking over a postmortem
can check that the record and the evidence reached them unchanged.

```bash
nova export-evidence path/to/capsule --key signing_key.pem --output evidence.zip
nova incident handover inc-0123abcd4567 --bundle evidence.zip \
  --key signing_key.pem --output handover.json
```

The output is a DSSE envelope holding an in-toto Statement
(`https://novafabric.ai/incident-handover/v0`): the record's id, classification, severity,
status, times and run ids, marked `operator_asserted`; each bundle's file name, SHA-256,
run ids, `signer_trust`, `signer_fingerprints` and `seal_notes`; `runs_without_evidence`;
`runs_with_unanchored_evidence`; `cause: not_stated`; and `does_not_prove`. The title and
history of the record are left out, and none of a bundle's records are copied. The
classification and run ids are signed as typed, and are not scanned for secrets.

A bundle carries the key that checks its own signature, so verifying it does not show who
signed it. The command applies the evidence trust list `nova serve` uses
(`NOVAFABRIC_EVIDENCE_TRUSTED_KEYS`, else `$NOVAFABRIC_HOME/evidence-trusted-keys.pem`):

- With a list, a bundle signed by any other key is refused, and `signer_trust` is `anchored`.
  A list that is named but missing, or cannot be read as keys, is refused too.
- Without one, the handover is written with `signer_trust: unanchored`, its runs are listed
  in `runs_with_unanchored_evidence`, and the command warns.

`seal_notes` holds what a bundle's signed run statements say their capsule's seal did not
cover. The command warns when there are any.

`--bundle` can be repeated. A bundle that does not verify, or holds no run the incident
names, is refused (exit 1, nothing written), as are an unknown incident, an unusable key and
an `--output` that is one of the inputs. The incident's status is not changed.

`--link KIND=REF` (repeatable, at most 100) signs a reference alongside the evidence. `KIND` is
`decision`, `approval`, `investigation`, `pull_request` or `retest`:

```bash
nova incident handover inc-0123abcd4567 --bundle evidence.zip --key signing_key.pem \
  --link approval=CHG-4411 --link pull_request=https://git.example/org/repo/pull/9 \
  --output handover.json
```

Each link is written to `links` as `kind`, `ref` and `source: operator_asserted`. **A link is a
claim, not evidence.** The signature shows that the key holder wrote that text; nothing fetches
it, and nothing shows that the target exists, that an approval was given, or that a retest
passed. `nova verify-envelope` prints the links with that limit. `REF` is one word of at most
2048 printable ASCII characters; a URL with a query string or a user name, and a value the
secret scanner matches, are refused (the scanner does not catch every secret). Without
`--link` there is no `links` field.

The recipient needs no incident database and no network:

```bash
nova verify-envelope handover.json --key signer.pub.pem --expected-key-id sha256:<id>
sha256sum evidence.zip          # compare with the digest inside the handover
nova verify evidence.zip --public-key signer.pub.pem
```

The signature does **not** show why the incident happened, that the record is true or
complete, that no other evidence exists, or when it was signed. Without
`--expected-key-id`, obtained from the signer separately, it does not show who signed.
`verify-envelope` checks the signature only; comparing the digests is the recipient's step.
The `--public-key` line applies when one key signed both the bundle and the handover.

#### nova evidence sample-index and verify-sample (experimental)

Hand a reviewer a sample of runs that they can check with no server, database or network.

```bash
printf '%s\n' <run-id> <run-id> <run-id> > runs.txt        # every run in scope
nova evidence sample-index --population runs.txt --size 2 --seed s1 \
  --key signing_key.pem --output sample-index.json
```

With no `--bundle`, the output names the sampled runs as having none. Export a bundle for
each with `nova export-evidence`, then run the command again with one `--bundle` per file.
`--select <run-id>` (repeatable) chooses by hand instead of `--size` and `--seed`.
`--control <ID> --control-release <release>` records AIUC-1 control IDs; only IDs are accepted.

The output is a DSSE envelope holding an in-toto Statement
(`https://novafabric.ai/audit-sample-index/v0`): the selection method, **every listed run
ID** (including those not sampled), the counts, each sample's bundle file name and SHA-256,
and `does_not_prove`. Nothing is copied out of a bundle. The seeded sample is the first N
run IDs ordered by `sha256(seed NUL run_id)`.
Whoever receives the index therefore sees the IDs of the runs that were not sampled; leave a
run out of the population if its ID must not be shared.

```bash
nova evidence verify-sample sample-index.json --bundle-dir bundles/ \
  --public-key signer.pub.pem          # --bundle-key if another key signed the bundles
```

The public key must reach the reviewer separately from the files. Each run is one of
`VALID`, `INVALID_SEAL` (bytes or signed content changed), `UNSIGNED`, `MISSING` (the named
bundle is not there), `INCOMPLETE` (the capture stopped part way), `UNVERIFIABLE` (unpinned
signer, unreadable or partly signed bundle) or `NOT_OBSERVED` (the index records no bundle).
The command exits 0 only when every sampled run is `VALID`.

`VALID` is about the seal. It does **not** show that a control is met, that the population is
every run, that the sample is representative, that a capture is complete, that the export
was authorized, or that the runs belong to one tenant. This is supporting evidence only:
NovaFabric has no AIUC accreditation or endorsement.

---

## Trust visualization and assurance commands (experimental, v0.59–v0.61)

Read-only projections over trust-layer evidence. Each command loads a JSON
document, renders a terminal report (or `--json`), and prints only references,
states, and short hash prefixes — never evidence bodies, field values, or full
hashes.

### nova merkle-tree \<document\> (experimental, ADR-0172)

Render an Evidence Provenance Merkle proof tree from a sealed capsule's hashes:
`leaf → intermediate → seal-root → tsr`. The tree is derived from NovaSeal's
canonical layer enumerator, so the recomputed root matches the sealed root
byte-for-byte. Full leaf hashes are never printed — only short prefixes
(ADR-0009); leaf labels are field paths, never values.

> **Why there is no `--capsule` here**, when `nova trust-radar` and
> `nova redaction-xray` both have one. The proof tree visualises **NovaSeal's**
> Merkle tree, which uses a different construction from the RFC 6962 tree behind
> `capsule_merkle_root` (pairwise with odd-duplicate padding, vs. `0x00`/`0x01`
> prefixes and a power-of-2 split). An adapter that computed leaves with one and
> combined them with the other produced a root matching *neither* — verified on a
> real capsule and reverted rather than shipped, because two honest-looking roots
> that disagree are worse than no proof tree. A correct adapter must use NovaSeal
> leaves and is only meaningful for a **sealed** capsule. See ADR-0172.

```bash
nova merkle-tree tree.json
nova merkle-tree tree.json --json --capsule-id run-42
```

Options:
- `<document>` (positional, required) — JSON with `leaf_hashes` (+ optional `labels` / `sealed_root` / `tsr_hash`)
- `--capsule-id TEXT` — capsule id to label the tree with. **A label only** — it selects nothing
- `--json` — emit the proof tree as JSON

Both `leaf_hashes` and `sealed_root` come from `<document>`, so a match shows the document is
self-consistent. The command reads no capsule and no `.seal/`; `nova verify` checks a capsule's
seal. The header says "root matches the supplied sealed_root", not "sealed" (as it did before).

Exit codes: `0` (rendered — root matches the supplied `sealed_root`, or none given), `1` (the recomputed root differs from the supplied `sealed_root`), `2` (missing or malformed input).

---

### nova trust-radar \<verification\> | --capsule \<dir\> (experimental, ADR-0173)

Render a Trust Attestation Radar from a capsule's verification output. The
input is a JSON object of the seven Trust-Layer guarantees (`signature_ok`,
`timestamp_ok`, `log_integrity_ok`, `redaction_coverage`, `secret_scan_clean`,
`policy_pass`, `eval_gate_pass`) — for example the summarized output of
`nova verify` plus the evidence-bundle scan flags. Any absent/null guarantee
becomes an `n/a` axis (e.g. an unsealed capsule has no `signature_ok`).

With `--capsule` the guarantees are derived from the capsule itself instead of
being supplied by hand (`trust/capsule_flags.py`). From a `<verification>` file they are
taken as given: the header then reads "(from supplied flags, not checked)", and `--json`
carries `flags_source: "supplied"` (`"capsule"` with `--capsule`).

**Absent is not false.** A guarantee the capsule cannot evidence renders `n/a`,
never `fail`:

| Guarantee | Source | When unavailable |
|---|---|---|
| `signature_ok` / `timestamp_ok` / `log_integrity_ok` | the same verification `nova verify <capsule-dir>` runs — `signature_ok` is true only when the signature also binds this directory (ADR-0251: `capsule.yaml`, `evidence_digests`, log-entry `capsule_id`) | Unsealed capsule, or a `novaseal.yaml` that does not load → `n/a`. **Unverified is not failed**, and "could not verify" is not "verification failed". With no `novaseal.yaml` at all the capsule is verified from its own files, as `nova verify` does. |
| `redaction_coverage` / `secret_scan_clean` | the capsule's `redaction-proof.json` | Captured without the masking pipeline → `n/a` |
| `policy_pass` / `eval_gate_pass` | **never derived from a capsule** | Always `n/a`. These are registry/promotion facts; a capsule records that a run happened, not whether an asset later cleared a gate. Inferring them would attach a promotion verdict to the wrong artifact. |

A capsule with no findings reports `redaction_coverage: 1.0` — nothing sensitive
to cover — rather than `0.0`, which would paint a clean capsule red.
When the proof has no findings but lists a skipped (unread) file, `secret_scan_clean`
is `0.5` (`warn`) and `redaction_coverage` is `n/a`.

A guarantee given as `NaN` or an infinite number (JSON parsers accept `NaN`) is
present but unreadable: it renders `fail`, never `ok`, so the verdict cannot be
`attested`.

```bash
nova trust-radar --capsule ~/.novafabric/capsules/01HX.../
nova trust-radar verify.json
nova trust-radar verify.json --json --capsule-id run-42
```

Options:
- `<verification>` (positional) — path to a JSON object of the 7 verification guarantees. Omit when using `--capsule`
- `--capsule PATH` — capsule directory to derive the guarantees from
- `--capsule-id TEXT` — label the radar with this capsule id. **A label only** — it selects nothing; use `--capsule` to read from a capsule
- `--json` — emit the radar model as JSON

A capsule holding files its seal does not cover, or sealed before per-file digests, is never
`attested`: the radar says `partial` at best, and lists the files (`not_covered_by_seal`). Beside
uncovered files the secret-scan and redaction axes are not `ok`: nothing read those files.

Exit codes: `0` (attested / partial / unsealed — informational), `1` (critical: a seal-integrity anchor — signature or log-integrity — failed), `2` (missing or malformed input).

---

### nova trust-path show | verify (experimental, ADR-0168)

**experimental** (ADR-0168 P2, NF-363). Read / verify the **transitive cross-org trust path**
recorded in a capsule's `facets.federation.trust_path`: an ordered, anchor-first chain of signed
delegation statements (OpenID-Federation trust-chain shape), each hop `{from_org, to_org,
statement_digest, anchor_digest, signature, subject_public_key[, max_path_length]}` — "A trusts C's
evidence via B" as a verifiable path, not an assertion.

- `nova trust-path show --capsule <run_id|dir> [--json]` — print the hops **unverified** (no
  signature is checked). Exit `0` whenever the capsule was read, including "no path recorded";
  `2` on a missing/unreadable capsule or a malformed path. Both verbs read `capsule.yaml` only as
  a regular file in the capsule directory: a symbolic link is refused (exit `2`), never followed.
  Org ids print literally, so an id containing `[` or `]` is not read as terminal markup.
- `nova trust-path verify --capsule <run_id|dir> --anchor ORG=PUBKEY.pem [--anchor …]
  [--max-depth N] [--revoked SUBJECT …] [--strict-depth] [--json]` — walk the path **offline**. Hop 0 must verify
  under an anchor **you** pin with `--anchor` (Ed25519 or ECDSA P-256 PEM public key); the
  capsule's own `trust_anchor` pin is never used. Every later hop must be signed by the key the
  previous hop vouched for, link `from_org` to the previous `to_org`, carry the same
  `anchor_digest`, and have a recomputable `statement_digest`. Passes only when the path is
  `acyclic`, has `no_broken_hop`, `terminates_at_anchor`, and touches no `--revoked` org id / key
  digest. A key digest matches a vouched key whichever valid SPKI encoding the hop carries (e.g. a
  compressed P-256 point); the canonical form is the one `leaf_key_digest` reports. A signed `max_path_length` or `--max-depth` overrun is flagged
  `delegation_depth_exceeded` — **not fatal** by default; the report separates
  `signed_depth_flags` from `policy_depth_exceeded`. `--strict-depth` makes a **signed**
  `max_path_length` overrun fatal (exit `1`, reason `signed_depth_exceeded`, OpenID Federation
  semantics); `--max-depth` stays a flag either way.

Exit codes for `verify`: `0` path verified; `1` walk failed — the first broken hop and a reason
code are printed (`anchor_not_pinned`, `anchor_org_mismatch`, `anchor_mismatch`, `broken_linkage`,
`statement_digest_mismatch`, `bad_signature`, `bad_subject_key`, `cycle`, `path_touches_revoked`,
`signed_depth_exceeded` (only with `--strict-depth`), `malformed_path`, `no_trust_path`); `2` usage/input error (capsule not found, bad or private-key
`--anchor` file). Paths are capped at 16 hops.

Every output, JSON included, carries the in-mission-boundary line: NovaFabric **walks** paths other
orgs signed; it is never the anchor, CA or trust authority, and a valid path proves the delegation
chain composes — **not** that the foreign evidence is correct. Revocation input is
verifier-supplied until the NF-369 record lands (future design); `nova federate` and
`nova trust-anchor add` remain **planned**.

```bash
nova trust-path show --capsule 01KZ...
nova trust-path verify --capsule 01KZ... --anchor orgA=./orgA-root.pub.pem
nova trust-path verify --capsule ./my-capsule --anchor orgA=./orgA-root.pub.pem \
  --max-depth 3 --revoked sha256:9f2c... --json
```

**Reference:** `src/novafabric/federation/trust_path.py`, `src/novafabric/cli/trust_path.py`.

---

### nova redaction-xray \<document\> | --capsule \<dir\> (experimental, ADR-0174)

Render a Redaction / Secret-scan X-Ray from a capsule's protection metadata: a
per-field state overlay, a coverage meter, and per-state counts. **No field
value is ever printed** — the command surfaces field paths and states only
(ADR-0174 §1); any value handed in alongside a record is dropped by the
projection.

With `--capsule` the report is built from the capsule's own
`redaction-proof.json` instead of a hand-assembled document. A capsule with
**zero findings is a genuine result** (nothing sensitive was detected), not an
error; a capsule captured without the masking pipeline says so explicitly
rather than failing opaquely.

Custom masker results (`masker_findings`, ADR-0135) are listed with the built-in
findings. A field where a masker failed (`masker_errors`) is `unknown`, so it
lowers coverage, and is listed under **masking FAILED** (`masking_failures` in
`--json`: `path`, `reason`, `action_taken`). `GET
/api/runs/{run_id}/redaction-xray` reports the same, and answers a proof it
cannot read with the failure `unreadable_proof` instead of an empty report.

```bash
nova redaction-xray --capsule ~/.novafabric/capsules/01HX.../
nova redaction-xray xray.json
nova redaction-xray xray.json --json --capsule-id run-42
```

Options:
- `<document>` (positional) — JSON with either `fields` (`[{path, state}]`, state one of `clear|redacted|secret_scrubbed|never_captured|unknown`) or raw `findings` (MaskingPipeline finding records; a `redaction-proof.json` works). Omit when using `--capsule`
- `--capsule PATH` — capsule directory to read `redaction-proof.json` from
- `--capsule-id TEXT` — label the report with this capsule id. **A label only** — it selects nothing; use `--capsule` to read from a capsule. When `--capsule` is used, the id comes from the proof's own `capsule_run_id`
- `--json` — emit the X-Ray report as JSON

Exit codes: `0` (report rendered), `2` (missing or malformed input, both a document and `--capsule`, or neither).

---

### nova assure-case \<document\> (experimental, ADR-0166)

Inspect an assurance-case document: structural validity, currency/drift, a
conformance receipt, and open defeaters. Prints only references and digests,
never evidence bodies.

The document is a JSON object with:
- `case` (required) — the argument graph: `{case_id, nodes[]}`
- `resolvable_digests` (optional) — a list of strings: the evidence digests that
  currently resolve; any other shape exits `2`
- `currency` (optional) — `{nodes[]}`, a currency ledger (needs `--as-of`)
- `conformance` (optional) — `{entries[]}`, standard/clause mappings
- `defeaters` (optional) — recorded challenges to nodes

A key that looks like a misspelling of one of these (`defeater`, `Defeaters`) exits
`2`, because it would be ignored. Other extra keys are allowed.

```bash
nova assure-case case.json
nova assure-case case.json --as-of 2026-06-01T00:00:00Z
nova assure-case case.json --json
```

Options:
- `--as-of TEXT` — ISO-8601 instant to evaluate currency at (required if the document carries a currency ledger; never inferred from the system clock)
- `--json` — emit a machine-readable JSON report

Exit codes: `0` (case structurally valid AND no defeater open), `1` (structurally invalid, or at least one defeater open — argument defeated), `2` (document missing/malformed, or a currency ledger present without `--as-of`).

---

### nova assure-coverage \<document\> (experimental, ADR-0166)

Report structural coverage of an assurance case — **counts and gaps, never a
grade**. Takes the same document shape as `nova assure-case` (minus
`conformance`).

```bash
nova assure-coverage case.json
nova assure-coverage case.json --as-of 2026-06-01T00:00:00Z --json
```

Options:
- `--as-of TEXT` — ISO-8601 instant to evaluate currency at (required if the document carries a currency ledger; never inferred from the system clock)
- `--json` — emit the coverage report as JSON

Exit codes: `0` (coverage report rendered), `2` (missing or malformed input).

---

### nova passport issue | verify (experimental, ADR-0149)

Portable agent-passport projection (ADR-0149 / NF-179): a green/amber/red
verdict projected from component refs, re-derivable offline.

```bash
nova passport issue refs.json          # human-readable passport
nova passport issue refs.json --json   # passport document (feed to verify)
nova passport verify agent-passport.json
```

`issue` options:
- `<document>` (positional, required) — JSON: `{agent_ref, present: {component: ref}, opaque: [...]}`;
  each `present` ref must be a non-empty string (`null`, a number, a list or `""` exits `2`)
- `--json` — emit the passport document as JSON

`verify` takes a passport document produced by `nova passport issue --json`,
re-derives the verdict offline, and confirms it matches the document. It prints
`consistent`, not `verified`: a passport is unsigned and `verify` does not resolve its
component refs, so it shows the document agrees with itself, not that it is authentic.

Exit codes: `issue` — `0` (rendered), `2` (malformed input). `verify` — `0` (recomputed status matches the document), `3` (status mismatch), `2` (malformed input).

---

### nova embodied odd show | trajectory verify (experimental, ADR-0162)

**Experimental** (ADR-0162 P2, NF-303 / NF-310). Reads `facets.embodied` from a
capsule's `capsule.yaml` offline — no robot, network, or control-plane contact.
Record-only: NovaFabric never controls, drives, flies or actuates anything, and
never decides whether an action was safe or in-ODD; every output prints that
in-mission-boundary line.

```bash
nova embodied odd show --capsule ./capsules/run-01HX            # declared ODD + excursions
nova embodied odd show --capsule 01HXAY7M5JZ8R7K4P9DPBYK2WX --json
nova embodied trajectory verify --capsule ./capsules/run-01HX   # walk perception→…→actuation
nova embodied trajectory verify --capsule 01HXAY7M5JZ8R7K4P9DPBYK2WX --json
```

Options (both): `--capsule` (required) — capsule directory or a bare run id
resolved under `NOVAFABRIC_CAPSULE_DIR`; `--json` — machine-readable output.
Under `--json` (in every `nova embodied` subcommand) an extra field whose YAML
value JSON has no type for — an unquoted date such as `recorded_on: 2024-05-01` —
is printed as its string form (ISO-8601 for dates), not refused.

`odd show` prints `odd_ref`, each excursion (`condition`, `observed`, `ts`,
always `in_odd: false`) in time order, and `verdict: null`. Zero excursions is
reported as "none recorded", never as "stayed in-ODD". A block carrying a
ruling — a non-null `verdict` or an `in_odd: true` excursion — is refused
(`AdjudicationRefusedError`).

`trajectory verify` walks the ordered hops and reports `acyclic`,
`no_broken_parent`, `monotonic` and `complete` (an actuation hop whose ancestry
reaches a perception root). Each defect is named by hop index: `broken_parent`,
`missing_parent`, `self_reference`, `forward_reference`, `duplicate_output`,
`ts_regression`, `empty_chain` (errors) and `stage_regression` (warning — a new
`perception` after an `actuation` is a closed loop, not a regression).

Exit codes: `0` — shown / chain intact; `1` — the recorded evidence is defective
(broken chain, ruling in the ODD block, malformed hop, raw payload, non-digest
ref); `2` — nothing could be checked (capsule not found/unreadable, or no
trajectory recorded for `trajectory verify` — absent is not a pass). `odd show`
with no ODD recorded exits `0` and says so. In every `nova embodied`
subcommand, a recorded block that cannot be walked for raw payloads — it
contains itself (a YAML alias such as `loop: &a [*a]`) or nests more than 64
levels deep — also exits `2` (`BoundaryPayloadError`): it was never fully
checked, so it is neither a pass nor a defect finding.

The other ADR-0162 surfaces (`nova embodied sensors|actuation|verify`,
`nova export-dssad`, `nova lineage embodied`) are **planned**, not shipped; the
P3 subcommands below are shipped `experimental`.

### nova embodied sim2real show | verify · teleop list · timing show (experimental, ADR-0162 P3)

**Experimental** (ADR-0162 P3, NF-304 / NF-305 / NF-308). Same offline,
record-only contract and in-mission-boundary line as `odd show` above; each
subcommand validates only the object it reports on.

```bash
nova embodied sim2real show   --capsule ./capsules/run-01HX              # NF-304 sim policy → real deployment
nova embodied sim2real verify --capsule 01HXAY --policy ./policy.ckpt    # re-hash local artifacts vs recorded digests
nova embodied teleop list     --capsule 01HXAY --direction autonomy_to_human --json   # NF-305 handoffs
nova embodied timing show     --capsule ./capsules/run-01HX              # NF-308 per-clock-domain evidence
```

Options: `--capsule` (required), `--json` (all four). `sim2real verify` also takes
`--policy`, `--env`, `--randomization` — local files to stream-hash (regular files
only, checked on the opened file, so a path swapped for a FIFO exits `2` instead of
waiting; capped at 64 GiB) and compare with `sim_policy_ref` / `sim_env_ref` /
`randomization_ref`. `teleop list` takes `--direction autonomy_to_human|human_to_autonomy`.

- `sim2real show` prints the four refs and `unbound`. An absent or unresolvable
  `sim_policy_ref` is recorded as `unbound: true` — shown, never an error.
- `sim2real verify` checks that `deployment_run_id` names this capsule's `run_id`
  (a `run:` prefix is ignored), notes when `sim_policy_ref` appears in this capsule's
  NF-202 `facets.model_provenance.checkpoint_chain`, and compares any supplied local
  artifact. Errors: `artifact_mismatch`, `deployment_mismatch`. Warnings (never
  fatal): `unbound`, `deployment_unchecked` (no `run_id`), `artifact_unreferenced`.
- `teleop list` prints each handoff (`ts`, `direction`, pseudonymous `operator_ref`,
  `trigger` code, `latency_ms`) in time order. A PII-shaped operator ref (e-mail,
  whitespace, bare phone-like digit run) is refused (`OperatorIdentityError`)
  without echoing it. Two consecutive handoffs in the same direction are a
  `direction_repeat` warning.
- `timing show` prints each clock domain's `source`, `offset_ms` (or
  "unrecorded") and `max_observed_latency_ms`, and warns
  (`undeclared_clock_domain`) for each sensor stream stamped against a domain the
  block does not describe. NovaFabric synchronizes, steers or corrects no clock.
  `timing show` is not named in the ADR-0162 spec's CLI list (NF-308 has no CLI
  there); it is attached to the existing `nova embodied` group as the read-only
  counterpart of the other `show` commands.

Exit codes: `0` — shown (including "none recorded") / nothing contradicts the
record; `1` — the recorded evidence is defective or contradicted (malformed block,
PII-shaped operator, prose trigger, out-of-order `ts`, duplicate clock domain,
non-finite or out-of-range milliseconds, digest or deployment mismatch); `2` —
nothing could be checked (capsule not found/unreadable or over the 64 MiB manifest
cap, a named artifact unreadable, an unknown `--direction`, or no `sim2real`
recorded for `sim2real verify` — absent is not a pass).

### nova hitl thread | context | override | rationale (experimental, ADR-0150)

Read-only views over the human-agent accountability records stored in a capsule's
`facets.conversation` block (NF-181 thread, NF-182 decision-context receipt, NF-187
override, NF-188 rationale). Nothing is written; `--capsule` takes a capsule directory
or a run id; `--json` emits deterministic JSON (sorted keys) with a `notice` field.
Table output prints capsule values (turn ids, identity refs, model refs) and `--turn`
literally: a `[...]` in them is text, never terminal markup.

```bash
nova hitl thread show     --capsule <dir|run-id> [--json]               # NF-181 turns in order, pseudonymous authors
nova hitl context show    --capsule <dir|run-id> --turn t2 [--json]     # NF-182 what the human saw + offline root re-check
nova hitl context verify  --capsule <dir|run-id> [--json]               # re-perform every receipt (fail-closed)
nova hitl override list   --capsule <dir|run-id> [--json]               # NF-187 human corrections
nova hitl rationale show  --capsule <dir|run-id> --turn t1 [--json]     # NF-188 agent's stated reason (digest)
```

`context verify` recomputes each receipt's `context_root` — an RFC 6962-style SHA-256
Merkle root over the ordered `shown_context` items, same construction as the capsule
Merkle root — and checks that its `turn_ref` resolves to exactly one turn.

Exit codes: `context verify` — `0` every receipt re-performs; `1` any receipt (or the
capsule) is defective: dangling `turn_ref`, root mismatch, two receipts for one turn,
a shown item rendered after `decided_at` (JSON: `shown_before_decision: false`,
`rendered_after_decision: [<index>, …]`; `null` when no `decided_at` is recorded),
a `decided_by` that did not author the human turn at `turn_ref`
(`decider_is_turn_author: false`; `null` for an agent/system turn),
malformed entry, unreadable capsule; `2` nothing to check. The table output prints
`shown_before_decision=` and `decider_is_turn_author=` on each receipt line
(`unchecked` where the JSON has `null`). `context show` /
`rationale show` exit `1` when the turn does not resolve, nothing is recorded for it, or
a stored record is defective. `override list` exits `1` on a dangling `turn_ref` or a
malformed entry, `0` for an empty list. `thread show` exits `1` on a broken
`parent_turn_id` or a repeated turn id, and `0` (saying so) when there is no conversation
facet. In every view (P3 `handoff list`, `acted-as` and `nova consent verify` included) a
`turn_ref` naming a turn id that occurs more than once in the thread does not resolve: it
is reported as dangling, never matched to the first such turn.

Every output carries the record-only notice: NovaFabric records what was shown, decided,
overridden and surfaced; it does not adjudicate the decision, grant or deny any right, or
certify that oversight was adequate or lawful. Records hold digests, short codes and
pseudonymous `human:` refs only — never prose or names. Records are written by the
library (`novafabric.hitl.record_decision_context` / `record_override` /
`record_rationale`, fail-open); there is no CLI writer for these three. P3 adds
`nova hitl handoff list` / `nova hitl acted-as` and `nova consent` (below).

### nova hitl handoff list | acted-as (experimental, ADR-0150 P3)

Read-only views over the NF-189 accountability handoff receipts and the NF-186
acted-on-behalf bindings stored in `facets.conversation` (`handoff`, `acted_on_behalf`).

```bash
nova hitl handoff list --capsule <dir|run-id> [--json]                                # NF-189 responsibility transfers
nova hitl acted-as     --capsule <dir|run-id> --turn t1 [--delegation <nf084.json>] [--json]  # NF-186 turn -> NF-084 hop
```

`handoff list` checks each receipt offline. `from_party` must differ from `to_party`
(compared after NFKC + case-fold, and two `fp:` refs where one hex is a prefix of the other
are the same party; a self-handoff is a defect; an `fp:` ref needs 16..64 hex). An `ed25519:` `sig` is
verified over the canonical record with the embedded `signer_key`; when the signer ref is
fingerprint-shaped (`human:fp:<hex>`) the key is also checked against that fingerprint
(`key_binding: fingerprint_match`), otherwise the key is reported `unbound` — the
key-to-party binding is not established. The fingerprint check applies regardless of
letter case. A `sha256:` `sig` is a reference to an external
signature envelope and is reported `reference_only`, never as verified. Each handoff also
shows `run_binding`, its signed `run_id` against the capsule's: `bound`, `mismatch` (it
names another run), `unbound` (no `run_id`, signed before it was required; a warning) or
`unchecked` (the capsule has no `run_id`). Exits `1` on a malformed or self-handoff record,
a dangling `turn_ref`, an invalid signature, a fingerprint mismatch, or a `run_binding` of
`mismatch`; `0` otherwise (including an empty list).

`acted-as` looks up each binding's `delegation_hop_ref` among the `grant_ref` values of an
NF-084 delegation document (`schemas/features/delegation-chain-v0.schema.json`, given with
`--delegation`, or `facets.delegation` when a capsule carries one) and surfaces the state
recorded in that document: `established`, `broken` (with `broken_hop` verbatim),
`unverified`, `absent`, `ambiguous` or `malformed`, labelled "as recorded by the NF-084
document, not re-verified" (`reverified: false` in `--json`). The binding's `principal_ref`
must match the hop's `granter` or the chain root's `granter` (NFKC + case-fold; `user:` in
the document equals `human:`), else the state is `principal_mismatch`. The hop is joined to
the bound turn: a `grantee` other than the turn's author is `grantee_mismatch`, and a turn
`at` later than the hop's `not_after` is `expired_at_turn` (`--json`:
`grantee_is_turn_author`, `expired_at_turn`, `null` when not checked; an unparsable
`not_after` is `malformed`). It never re-verifies the chain. `--delegation` is capped at
4 MiB. Exits `0` only when the turn resolves, has a binding, and every bound hop is
`established`; `1` otherwise (including `principal_mismatch`, `grantee_mismatch` and
`expired_at_turn`).

### nova consent record | withdraw | show | verify | attest | verify-attestation (experimental, ADR-0150 P3)

NF-183 consent receipts in an ISO/IEC TS 27560 / W3C DPV-shaped structure (`consent_id`,
`subject_ref`, `purpose`, `action`, `given_at`, `expiry`, `withdrawable`, `withdrawn_at`,
`receipt_digest`), stored in `facets.conversation.consent`.

```bash
nova consent record --capsule <dir|run-id> --subject human:fp:<hex> --purpose dpv:ServiceProvision \
    --scope dpv:Store [--scope …] [--expiry <iso>] [--given-at <iso>] [--consent-id <id>] \
    [--turn <turn_id>] [--not-withdrawable] [--dry-run] [--force-unseal] [--json]
nova consent withdraw --capsule <dir|run-id> --consent-id <id> [--withdrawn-at <iso>] \
    [--dry-run] [--force-unseal] [--json]
nova consent show   --capsule <dir|run-id> [--json]
nova consent verify --capsule <dir|run-id> [--json]
nova consent attest --capsule <dir|run-id> --key <ed25519.pem> [-o <file>] [--json]
nova consent verify-attestation --capsule <dir|run-id> --attestation <file> \
    --public-key <ed25519.pub.pem> [--json]
```

`record` builds the receipt, binds `receipt_digest` (SHA-256 over the canonical receipt,
extension fields included, `withdrawn_at` excluded) and atomically rewrites `capsule.yaml`.
That changes the capsule Merkle root, so any seal or signature issued over the capsule
earlier must be re-issued. It exits `1` when the receipt is refused (non-`human:` or
email-shaped subject, prose in a concept field, `expiry` not after `given_at`, a `--turn`
that does not resolve, a duplicate `consent_id`). `--dry-run` prints without writing.
A NovaSeal-sealed capsule (`.seal/` present) is **refused** (exit `1`, `capsule.yaml`
untouched, `nova verify` still passes) unless `--force-unseal` is passed; the write then
proceeds with a loud warning that the existing seal no longer verifies and must be
re-issued. A symlinked `capsule.yaml` or capsule directory is always refused.

`withdraw` (**experimental**) records that a stored consent was withdrawn: it sets
`withdrawn_at` (default: now, UTC) on the one receipt with `--consent-id` and atomically
rewrites `capsule.yaml` under the same sealed-capsule / `--force-unseal` / symlink rules as
`record`. The receipt is never deleted, and its `receipt_digest` still verifies because the
digest excludes `withdrawn_at`. It exits `1` when refused: unknown or duplicated
`consent_id`, a stored receipt that is malformed or **fails its digest check** (withdrawing
would launder a tampered record), a receipt recorded `withdrawable: false`, one already
withdrawn (a withdrawal is recorded once and never moved), or a `--withdrawn-at` that is not
ISO-8601, precedes `given_at`, or lies more than 5 minutes in the future. `--json` emits
`{receipt, index, written, notice}`.

`verify` recomputes every `receipt_digest`, resolves any `turn_ref`, flags a duplicate
`consent_id`, and prints the `capsule.yaml` digest the receipts bind through (the binding
to the capsule root is transitive; for a signed binding use `attest`). Exit `0`
intact, `1` defective, `2` nothing to check. `show` exits `1` on a malformed entry.

`attest` refuses a sealed capsule whose seal does not cover every file (works today), by the
rule signed evidence attestations follow (see `nova evidence`): a file added after sealing or a
seal made before per-file digests exits `1`, a seal that fails verification exits `2`, and
nothing is written. A `record` or `withdraw` with `--force-unseal` leaves a seal that fails, and
no command re-seals a capsule, so `attest` refuses that capsule too, and a capsule sealed by
`nova capture` cannot be consent-attested after such a change. A never-sealed capsule is attested as before.

`attest` (**experimental**) signs an in-toto Statement v1 (DSSE, the shared writer in
`evidence/intoto.py`, ed25519 `LocalSigner`) with predicate type
`https://novafabric.io/consent-attestation/v0`. It has one subject per receipt
(`consent/<consent_id>` with its `receipt_digest`) and a predicate carrying each receipt's
`receipt_digest`, `withdrawn_at` and a `withdrawal_digest` binding the withdrawal event, a
`consent_set_digest`, and the capsule's RFC 6962 Merkle root (the Evidence Bundle
construction; the NovaSeal pairwise root is not used). It writes a **sidecar file** (default
`./<run_id>.consent.intoto.json`; a `run_id` that is not one safe file name is refused
unless `--output` is given) and never touches the capsule, so a sealed capsule stays
sealed. Re-run it after `withdraw` to bind the withdrawal. It exits `1` when nothing can be
attested (no receipts, a malformed or digest-failing receipt, an unusable key).

`verify-attestation` (**experimental**) checks, offline, the DSSE signature against the
supplied public key (the envelope `keyid` must name it), the statement framing, the
predicate's own digests, and every attested receipt against the capsule. Exit `0` ok; `1`
invalid (bad signature or structure, a receipt edited since attestation, a withdrawal removed
or moved, a consent dropped, or a statement that covers no receipt or names no `run_id`,
which `attest` never writes); `3` stale (not tampered, but a consent was withdrawn or recorded
or the capsule root changed after attestation — re-attest). Not yet included in
`nova export-evidence` bundles: store the sidecar next to the bundle. The signing key's trust
(who holds it) is outside this check.

Every output carries the notice that NovaFabric records the receipt and does not assert the
consent was freely given, informed, specific, lawful, or otherwise legally valid.

Worked example (temporary `NOVAFABRIC_HOME`; key made with `openssl genpkey -algorithm
ed25519 -out k.pem`, public half with `openssl pkey -in k.pem -pubout -out k.pub.pem`). The
attestation verifies, then a withdrawal makes it **stale** (exit `3`), not invalid:

```text
$ nova consent record --capsule $RID --subject human:fp:aaaaaaaaaaaaaaaa \
      --purpose dpv:ServiceProvision --scope dpv:Store --consent-id c1        # exit 0
$ nova consent attest --capsule $RID --key k.pem -o att.json
Wrote consent attestation att.json
$ nova consent verify-attestation --capsule $RID --attestation att.json --public-key k.pub.pem
  OK signature DSSE signature verifies against the supplied key
  ...
  OK receipts every attested receipt matches the capsule
Status: ok                                                                       # exit 0
$ nova consent withdraw --capsule $RID --consent-id c1
$ nova consent verify-attestation --capsule $RID --attestation att.json --public-key k.pub.pem
  STALE c1: withdrawn after attestation (at 2026-10-02T10:47:26Z)
  STALE capsule Merkle root changed since attestation
Status: stale                                                                    # exit 3
```

---

## Incident forensics and subject-rights commands (experimental, ADR-0155/0161)

Read-only reconstructions over already-sealed evidence supplied as a JSON
document. Missing evidence is shown as `gaps`, never raised (fail-open); the
commands print references and states only.

### nova forensics timeline (experimental, ADR-0155)

Render an incident's forensic timeline: a deterministic
(byte-identical-on-re-run) view over the event records of an evidence document.

The records are taken from the document as written: without `--capsule-root`,
no capsule is opened and the output says `Source capsules: not checked`
(`"source_checks": null` in JSON). With `--capsule-root DIR`, every distinct
`source_capsule` is looked up by name in `DIR` and its seal is verified offline,
from the capsule alone (no local Merkle log, no network), like `nova verify`.
Each capsule gets one status — `verified`, `failed` (seal does not verify, or
not a capsule directory, or a linked `.seal`), `unsealed`, `missing`,
`unsafe-name` (a path separator, `..`, or a symbolic link: never followed) or
`not-checked` (past 1000 capsules) — and each status other than `verified`
also adds a gap. A `verified` seal shows the capsule is intact; it does not
show that the document's records match that capsule's contents.

Each `ts` must be a timezone-aware ISO-8601 timestamp (`Z` or an explicit
offset such as `+02:00`). Events are ordered by the UTC instant `ts` names,
then by the `ts` string, `source_capsule` and `seq`; `ts` is printed as
written. A `ts` without an offset, or not ISO-8601, is malformed input (exit `2`).

```bash
nova forensics timeline incident-evidence.json
nova forensics timeline incident-evidence.json --json
nova forensics timeline incident-evidence.json --capsule-root ~/.novafabric/capsules
nova forensics timeline incident-evidence.json --capsule-root ./capsules --require-verified
```

Options:
- `<evidence>` (positional, required) — JSON: `{incident_id, events: [{ts, source_capsule, seq, kind}], gaps?}`
- `--json` — emit the timeline as JSON
- `--capsule-root DIR` — verify the seal of every capsule the events cite, looked up by name in `DIR`
- `--require-verified` — exit `1` unless every cited capsule verifies (needs `--capsule-root`)

Exit codes: `0` (timeline rendered), `1` (`--require-verified` and a cited
capsule did not verify; the timeline is still printed), `2` (missing or
malformed input, `--capsule-root` not a directory, or `--require-verified`
without `--capsule-root`).

---

### nova dsar assemble (experimental, ADR-0161)

Assemble a subject's cross-capsule DSAR package: a deterministic assembly of
every capsule that processed a subject, keyed on the **HMAC pseudonym** — the
raw subject id never enters the artifact.

```bash
nova dsar assemble subject-records.json
nova dsar assemble subject-records.json --json
```

Options:
- `<document>` (positional, required) — JSON: `{subject_hmac, records: [{capsule_id, categories}], gaps?}`.
  `subject_hmac` is `sha256:` and 64 lowercase hex digits, as printed by `nova subject-proof`;
  anything else is refused. The other fields are not checked for identifiers.
- `--json` — emit the DSAR package as JSON

Exit codes: `0` (package rendered), `2` (missing or malformed input).

---

### nova dsar sla (experimental, ADR-0161)

Compute a DSAR's turnaround against a deadline (default GDPR Art. 12(3), one
month). `met_deadline` is a factual `fulfilled_at <= deadline` comparison over
recorded timestamps — evidence a request was met on time, not a compliance
verdict.

```bash
nova dsar sla request.json
nova dsar sla request.json --json
```

Options:
- `<document>` (positional, required) — JSON: `{request_open, fulfilled_at, deadline?, subject_hmac?}` (ISO 8601 UTC).
  `subject_hmac`, when given, has the same format as for `dsar assemble`.
- `--json` — emit the SLA record as JSON

Exit codes: `0` (record rendered, whether or not the deadline was met), `2` (bad input).

---

## Lifecycle events and webhooks (experimental, ADR-0137)

Opt-in outbound surface: on defined lifecycle transitions NovaFabric emits one
structured, non-sensitive event record to a local append-only `events.jsonl`
and, optionally, POSTs it to user-configured webhook URLs so your **own**
CI/automation can react. Strictly opt-in — nothing is emitted until you set
`NOVA_EVENTS_LOG`, `NOVA_EVENTS_WEBHOOK` and/or `NOVA_EVENTS_COMMAND`; there is no default
destination. Delivery is emit-and-forget: fail-safe (a broken webhook can
never break a capture or validation), bounded retries (`NOVA_EVENTS_MAX_RETRIES`,
default 2), no queue, no delivery guarantee — the local log is the durable
record. Each event is appended to it under a lock in one write; when the log
ends in a record cut short (a writer killed mid-write), the next event starts on
a line of its own, so only the cut record is lost (`nova events tail` warns and
skips it). Payloads carry only refs, digests, enums, and counts (never
prompt/response text or secrets) and pass the capsule secret scanner before
leaving the process. Optional HMAC-SHA256 signing (`NOVA_EVENTS_SIGN_SECRET`)
adds a `signature` field and an `X-NovaFabric-Signature` header.

Wired transitions (**works today**): `capsule.created` (`nova capture`),
`capsule.validated` (`nova validate` on a capsule), `policy.failed` (a denied
promotion policy gate, also when `--force` overrides it) and `retention.applied`
(a retention action that took effect). The remaining taxonomy (`promotion.*`,
`promotion.bypass.*`) is defined in `schemas/lifecycle-event.schema.json` and
can be emitted manually; wiring those transitions is **planned** (ADR-0137 P3),
as are `tail --follow` and NovaSeal signing. The local command sink is **experimental** (below).

### nova events tail

```bash
export NOVA_EVENTS_LOG=~/.novafabric/events.jsonl
nova events tail                                  # summary lines
nova events tail --type capsule.created --json    # filter + raw JSON
nova events tail --since 2026-07-15T00:00:00Z --last 10
nova events tail --log ./events.jsonl            # read another log file
```

`--log PATH` reads that events log instead of `$NOVA_EVENTS_LOG`.
A line that is not a UTF-8 JSON object is skipped with a warning on stderr.

### nova events emit

Manually emit one event through the configured sinks — for testing a wired CI
hook end-to-end.

```bash
NOVA_EVENTS_WEBHOOK=https://ci.internal.example/nova-hook \
nova events emit --type policy.failed \
  --subject policy:promotion:agent-a@1.4.0 \
  --payload '{"gate": "eval-regression", "decision": "deny"}'
```

Further options: `--digest sha256:…` — optional content digest of the subject; `--source TEXT` —
emitting component recorded in the event (default: `nova events emit`).

Exit 1 when no sink is configured; delivery itself is best-effort.

### Local command sink (experimental)

`NOVA_EVENTS_COMMAND` names a local command that receives each event as one
JSON line (UTF-8, newline-terminated) on its standard input — for example a
script that starts a CI job. It works with or without the log and webhooks.

```bash
NOVA_EVENTS_COMMAND="./scripts/on-nova-event.sh --queue nightly" \
nova events emit --type capsule.created --subject capsule:run-abc123
```

- **No shell.** The value is split into arguments the way a POSIX shell
  splits words (quotes are honoured), then run directly. Pipes, redirections
  and variable expansion need an explicit `sh -c '…'`. A value that cannot be
  split (an unclosed quote) is ignored with a warning, and no command sink is
  configured.
- **Bounded.** Each run is limited by `NOVA_EVENTS_TIMEOUT_S` (default 5,
  capped at 60 seconds; the command is killed when it runs past it). A non-zero
  exit or a timeout is retried up to `NOVA_EVENTS_MAX_RETRIES` times (default 2,
  capped at 5). A command that cannot start (not found, not executable) is not
  retried.
- **Fail-safe.** A failing command is logged and dropped; it never fails the
  capture, validation or `nova events emit` that emitted the event. The
  command's own stdout and stderr are discarded.
- **No recursion, no secret.** The command does not inherit
  `NOVA_EVENTS_COMMAND`, so a hook that itself runs `nova events emit` or
  `nova validate` does not start itself again. It does not inherit
  `NOVA_EVENTS_SIGN_SECRET` either; when signing is on it receives the signed
  record.
- **Treated as outbound.** The command may forward the event anywhere, so it
  receives the same record a webhook does: the local-only `capsule_dir`
  payload key is removed.
- Emission runs on the path of the command that produced the event, so a slow
  hook delays that command by up to its timeout times its attempts. Logs name
  only the executable's file name, never its arguments.

---

## Compliance evidence commands (v0.15.0, BQ-005)

These commands require `pip install 'novafabric[compliance]'` for full functionality.

> **OQ-01 status:** the capture PII gate is no longer in legal-hold mode (ADR-0069, v0.44.0). `nova subject-proof` (below) only reads the redaction index; it erases nothing. Crypto-shredding a data subject's wrapping key is [`nova pii erase`](#nova-pii-erase-subject_id). **Corrected 2026-09-02:** this note also named `nova erasure request`, which never destroyed anything — it printed a success message and did nothing, and now fails loudly.

### nova export-annex-iv \<capsule\> --output-dir \<dir\> --deployment-id \<id\>

Export EU AI Act Annex IV technical documentation from a Run Capsule (Regulation (EU) 2024/1689 Art. 11). Produces a JSON-LD file covering all 15 mandatory Annex IV elements, with an optional PDF.

```bash
nova export-annex-iv ~/.novafabric/capsules/01HX.../ \
  --output-dir ./compliance/ \
  --deployment-id "prod-eu-classifier-v2"

nova export-annex-iv <capsule> \
  --output-dir ./compliance/ \
  --deployment-id "prod-eu-classifier-v2" \
  --pdf    # requires weasyprint
```

Options:
- `--output-dir, -o PATH` (required) — directory to write `annex-iv-<deployment_id>.jsonld`
- `--deployment-id TEXT` (required) — operator-assigned deployment identifier
- `--pdf / --no-pdf` — also render a PDF (requires `weasyprint`, included in `novafabric[compliance]`). Every value is HTML-escaped before rendering, so the PDF shows capsule and operator text literally.

Output fields include: system description, intended purpose, training data characteristics, human oversight measures, robustness metrics, and post-market monitoring plan. Fields are marked `complete`, `partial`, or `missing` based on capsule content: an empty manifest value counts as absent, and a `*_ref` key (such as `environment_ref`) counts only when the file it names is a regular file inside the capsule. Each element carries an [`evidence_source`](#provenance-marking--evidence_source-adr-0197-experimental) provenance marker (ADR-0197). An element is `capsule_verified` only if the capsule is unsealed or its seal verifies. If a `.seal` is present and fails verification, the document is still written (exit `0`, with a warning): those elements are `unverifiable` with no reference, and `seal_status` and `seal_reason` at the top of the document say why. `annex-iv-document.schema.json` declares both as optional properties (`seal_status` is one of `invalid`, `digest_mismatch`, `not_covered`) and keeps its `$id`; a copy of the schema taken earlier allows no unknown property, so it rejects a document that carries them.

Exit codes: `0` (success), `1` (missing compliance extra or export error).

---

### nova export-nis2 \<capsule\> --output \<file\> --incident-id \<id\>

Export a NIS2 incident report (Directive (EU) 2022/2555 Art. 23) from a Run Capsule.

```bash
nova export-nis2 ~/.novafabric/capsules/01HX.../ \
  --output incident-report.json \
  --incident-id "INC-2026-0042" \
  --phase 1    # initial report (≤24h, default)

nova export-nis2 <capsule> --output report.json --incident-id INC-001 --phase 2   # ≤72h
nova export-nis2 <capsule> --output report.json --incident-id INC-001 --phase 3   # ≤1 month
```

Options:
- `--output, -o PATH` (required) — path to write the NIS2 incident report JSON
- `--incident-id TEXT` (required) — operator-assigned incident identifier
- `--phase INT` — reporting phase: `1` (initial, ≤24h), `2` (detailed, ≤72h), `3` (final, ≤1 month). Default: `1`

Fields requiring cross-session lineage (cap-006) are explicitly marked `missing` with reason `requires_cap_006_cross_session_lineage`.

From phase 2, `actions_taken` lists the denied calls in `tool-permission-events.jsonl` and the
older spelling `tool_permission_events.jsonl`. A line that is not a JSON object is skipped, and
`actions_taken` is then `partial` / `unverifiable` with a reason that counts the skipped lines:
a denial may be missing. Events read from the legacy file make `actions_taken` `unverifiable`,
because the capsule reference does not digest that file.

A field read from the capsule is `capsule_verified` only if the capsule is unsealed or its seal
verifies. If a `.seal` is present and fails verification, the report is still written (exit `0`,
with a warning): those fields are `unverifiable`, the reason names the seal failure, and
`seal_status` and `seal_reason` sit at the top of the report.

Exit codes: `0` (success), `1` (missing compliance extra or export error).

---

### nova export-ropa \<capsule\> --output \<file\>

Export a GDPR Art.30 Records of Processing Activities (RoPA) entry from a Run Capsule (cap-007).

```bash
nova export-ropa ~/.novafabric/capsules/01HX.../ --output ropa-entry.json

nova export-ropa ~/.novafabric/capsules/01HX.../ \
  --output ropa.json \
  --controller-name "Acme Corp" \
  --controller-contact "dpo@acme.example"
```

Options:
- `--output, -o PATH` (required) — path to write the RoPA JSON-LD document
- `--controller-name TEXT` — GDPR Art.30(1)(a) controller name (operator-declared; marked missing if omitted)
- `--controller-contact TEXT` — controller contact / DPO email

Output is a JSON-LD document with `gdpr:` and `nova:` namespaces. Fields derivable from
capsule metadata are populated automatically; operator-declared fields are stubs with
`missing_fields` markers. Use `--controller-name` / `--controller-contact` to complete the entry.

**Seal check.** A capsule with no `.seal` exports as before, without the `dsse_envelope_signing`
security measure. A valid `.seal` adds that measure; it means the bytes the seal names are
unchanged since sealing, not who signed them; it is a signing measure, not a claim that the
capsule's evidence streams are tamper-evident. A `.seal` that exists but fails verification (the
capsule was edited after sealing, or the seal is damaged, substituted or not a directory) is
refused: exit `2`, no file written, and a message naming `nova verify <capsule>` for the reasons.
It is never reported as merely unsigned. The seal is the only security measure the entry lists
from the capsule; a file named `evidence_bundle.json` adds none (releases up to v0.110.0 listed
`evidence_bundle_integrity` for one without checking it).

Exit codes: `0` (success), `1` (export error), `2` (usage error, or the capsule's seal fails verification).

---

### nova export-nist-rmf \<capsule\> --output \<file\>

Export a NIST AI RMF 1.0 quantitative risk assessment report from a Run Capsule (cap-009).

```bash
nova export-nist-rmf ~/.novafabric/capsules/01HX.../ --output nist-rmf.json
```

Options:
- `--output, -o PATH` (required) — path to write the NIST AI RMF JSON report

Derives scores for all four NIST AI RMF Core functions:
- **GOVERN** (GV-1.1 policy coverage, GV-1.2 evidence signing). GV-1.2 verifies the
  capsule's NovaSeal `.seal`: `1.0` when it verifies, `0.0` (and `.seal` in
  `missing_evidence`) when the capsule has none. A `.seal` that fails verification refuses
  the export with exit `1` and a message naming `nova verify <capsule>`. Releases up to
  v0.110.0 scored GV-1.2 `1.0`, compliant, from the mere presence of a file named
  `evidence_bundle.json`, which NovaFabric never writes into a capsule.
- **MAP** (MP-2.1 tool permission observability, MP-2.2 capture level adequacy).
  MP-2.1 reads `tool-permission-events.jsonl`, which **this version does not capture**
  (no NovaFabric producer writes it). When the file is absent the metric is reported with
  `value: null`, `compliant: null`, `measurement_method: "not_captured"` and listed under
  `not_captured_evidence` (an empty file is treated the same way) — it is excluded from the scores and is never counted as a
  non-compliant metric or as `missing_evidence`. A capsule that does carry the file (written
  by your own code through `CapsuleWriter.append_tool_permission_event`) is scored as before.
  An older capsule with only the legacy `tool_permission_events.jsonl` is accepted too, and
  `data_source` names the file that was found.
- **MEASURE** (MS-2.5 eval performance score, MS-2.6 regression detection)
- **MANAGE** (MG-2.2 PII redaction records — a count of `redaction_manifest.json` entries, with no threshold or verdict, because no detection denominator is recorded; releases up to v0.107.0 reported a 1.0 "rate", compliant, from a single entry — and MG-4.1 lifecycle management score)

`risk_level` = `low|medium|high|critical` based on overall score and non-compliant metric count.
`completeness` = `complete|partial` based on whether all expected evidence files are present
and readable. A source that is present but unreadable is listed in `missing_evidence` as
`<file>:parse_error` (for MS-2.6, `regression_report.json:parse_error`; an absent
`regression_report.json` is optional and not listed).

Exit codes: `0` (success), `1` (export error).

---

### nova subject-proof \<subject-id\>

Report the redaction records indexed for a data subject (GDPR Art.17). HMACs the subject ID with `NOVA_PII_PEPPER`, queries the `RedactionSubjectIndex`, and returns a `redaction_proof_report.json`. It reports what the index says; it does not re-open or re-check any capsule.

With NovaSeal configured and `--output` set, the report is also sealed (`<name>.seal.json`) with the signing intent `authored`: the signer produced this report, nothing more. A run that writes the report again removes the previous `.seal.json` first, so a report that could not be sealed has no seal beside it.

> **Requires:** `NOVA_PII_PEPPER` environment variable (the same pepper value used during capture). This command will exit 1 if the env var is not set.

```bash
NOVA_PII_PEPPER="<secret>" nova subject-proof "user@example.com"

NOVA_PII_PEPPER="<secret>" nova subject-proof "user@example.com" \
  --output proof.json \
  --key ~/.novafabric/keys/signing_key.pem
```

Options:
- `<subject-id>` (positional, required) — data-subject identifier (email, phone, GDPR subject ID, etc.)
- `--db PATH` — path to `redaction_subject_idx.db` (default: `$NOVAFABRIC_HOME/compliance/redaction_subject_idx.db`)
- `--key PATH` — ed25519 private key for signing the proof report; if it cannot sign (another key type, a corrupt
  file) the command exits `1` and writes nothing — it never falls back to an unsigned proof
- `--output, -o PATH` — path to write `redaction_proof_report.json` (default: stdout)

Exit codes: `0` (index queried, with or without records for the subject), `1` (env var missing, compliance extra missing, redaction index not found, DB error, or `--key` failed to sign). On exit `1` no report is written.

---

## Sector and transparency export commands (experimental)

Thirteen read-only renderers that project supplied references and sealed
evidence into sector-specific disclosure and attestation artifacts. Shared
conventions:

- each command takes one positional JSON document path and supports `--json`
  for a machine-readable artifact;
- exit codes are `0` (artifact rendered) and `2` (missing or malformed input) —
  rendering never mutates a capsule;
- outputs are **evidence artifacts, not judgments**: register/database entries
  are explicitly `DRAFT`, claims are declared claims, and the scorecard is
  coverage — the commands never certify, score, or judge compliance.

| Command | Framework / audience | ADR |
|---|---|---|
| [`nova export-compliance`](#nova-export-compliance-subcommand) | EU AI Act / ISO 42001 / NIST GenAI + CSA exporters | ADR-0107 |
| [`nova export-model-risk`](#nova-export-model-risk-evidence) | SR 26-2 / SR 11-7 model-risk evidence | ADR-0159 |
| [`nova export-model-independence`](#nova-export-model-independence---model-id) | Model-validation independence (ADR-0058 maker-checker) | ADR-0159 |
| [`nova export-retention`](#nova-export-retention---bundle-zip) | SEC 17a-4 / MiFID retention posture + RFC 3161 timestamp | ADR-0159 |
| [`nova export-adverse-action`](#nova-export-adverse-action---run-id-id) | ECOA / Reg B specific-reasons evidence (not a notice) | ADR-0159 |
| [`nova export-cat`](#nova-export-cat---run-id-id) | CAT-style lifecycle agent-event trail (SEC Rule 613 pattern; not a CAT submission) | ADR-0159 |
| [`nova export-part11`](#nova-export-part11-document) | 21 CFR Part 11 electronic records | ADR-0160 |
| [`nova export-rai-scorecard`](#nova-export-rai-scorecard-document) | Responsible-AI coverage scorecard | ADR-0158 |
| [`nova export-public-annex-viii`](#nova-export-public-annex-viii-document) | EU AI Act Annex VIII public DB (DRAFT) | ADR-0169 |
| [`nova export-transparency-register`](#nova-export-transparency-register-document) | Algorithm registers: ATRS / Amsterdam / Helsinki (DRAFT) | ADR-0169 |
| [`nova export-public-disclosure`](#nova-export-public-disclosure-document) | Public-sector disclosure record (DRAFT) | ADR-0169 |
| [`nova export-foia`](#nova-export-foia-document) | FOIA / public-records decision export (DRAFT) | ADR-0169 |
| [`nova export-whistleblower`](#nova-export-whistleblower-document) | Source-protecting whistleblower attestation | ADR-0169 |
| [`nova export-citizen-explanation`](#nova-export-citizen-explanation-document) | Subject-facing decision explanation | ADR-0169 |
| [`nova export-public-incident`](#nova-export-public-incident-document) | Public-interest incident summary (DRAFT) | ADR-0169 |
| [`nova export-election-disclosure`](#nova-export-election-disclosure-document) | Election / civic content-provenance disclosure | ADR-0169 |
| [`nova export-accessibility-claim`](#nova-export-accessibility-claim-document) | Declared accessibility-conformance claim | ADR-0169 |
| [`nova export-control-attestation`](#nova-export-control-attestation-document) | Governance-control attestation pack | ADR-0170 |
| [`nova insurance`](#nova-insurance) | Liability chain / SLA breach / coverage trigger / insurability classification evidence (experimental) | ADR-0170 |

### nova export-model-risk \<evidence\>

Assemble an SR 26-2 / SR 11-7 model-risk evidence file from per-pillar refs.

```bash
nova export-model-risk evidence.json --json
```

- `<evidence>` — JSON: `{model_id, development[], independent_validation[], ongoing_monitoring[], model_inventory[], partial[]}`

Each `[]` field must be a list of non-empty strings. A bare string, an object or a blank
entry is refused (exit 2). Use `[]` or omit the field when there is no evidence. A key not
listed above, or a name in `partial` that is not one of the four pillars, is refused too
(exit 2).

---

### nova export-model-independence --model \<id\>

**Experimental** (ADR-0159 D2 / NF-276). Unlike the document-driven renderers
above, this command *reads* the shipped ADR-0058 maker-checker records itself —
the registry `promotion_proposals` rows written by `nova promote propose` /
`nova promote approve` (opened read-only), plus, per `--capsule-id`, the NovaSeal
DSSE bundles written by `nova seal propose` / `nova seal approve`, whose outcome is
taken verbatim from the shipped `verify_sod` verifier. It renders whether the
validator (checker) identity differs from the developer (maker) identity.
**It asserts only that independence was recorded — never that validation was
sufficient, and never a rating.** A single-identity approval is `missing` with
reason `single-identity approval`; an open proposal, a bypass, or a record that
failed SoD verification is `missing` with its reason. So is a registry row written before ADR-0312 (no `signoff_scheme`): its identities were never checked against the signer trust list, so it cannot evidence independence (releases up to v0.107.0 rendered it `complete`). A `--capsule-id` record is
verified against that capsule's content (`capsule.yaml`, resolved like `nova seal verify`):
an approval of content changed since, or of a capsule that does not exist here, failed SoD
and is `missing` — releases up to v0.107.0 exported it as complete independence. The
single-sign-off `nova approve` table is not read (it records no developer identity).

```bash
nova export-model-independence --model credit-scorer@2.1
nova export-model-independence --model credit-scorer --capsule-id <capsule-id> --json
```

- `--model` — asset id, `name` or `name@version` (required)
- `--capsule-id` — also read the NovaSeal maker-checker bundle for this capsule (repeatable)
- `--db` — registry database (default `$NOVAFABRIC_DB_PATH` or `$NOVAFABRIC_HOME/registry.db`)
- `--data-dir`, `--policy-db` — NovaSeal bundle directory and policy DB (defaults as `nova seal`)
- `--json` — machine-readable artifact

A `--capsule-id` record is verified against the promote trust root, which this command reads
only from the environment: `NOVAFABRIC_PROMOTE_CA_BUNDLE=<pem>`, or for local development
`NOVAFABRIC_PROMOTE_INSECURE_SELF_SIGNED=1`. It has no `--ca-bundle` or `--insecure-self-signed`
flag; with neither variable set the record is `missing`, and its reason names the two variables.

Exit codes: `0` (rendered, including `missing` fields), `2` (unreadable registry or malformed model id).

---

### nova export-retention --bundle \<zip\>

**Experimental** (ADR-0159 D5 / NF-277). Attests the retention *posture* over one
or more Evidence Bundles — the registry `retention-policy.yaml` window and deletion
mode, the legal-hold state from the shared hold store (`nova hold` / `/api/holds`), each run's WORM lock (local adapter
`worm.db`, reported `partial` because it is dev/test only — a row with a legal hold
from the adapter's `lock()` reads as held with no expiry and lists its hold ids — or an S3 / Azure / GCS
`WormReceipt` supplied via `--worm-receipts`), the **RFC 3161 trusted timestamp as
actually recorded in each bundle** by `nova export-evidence --timestamp` (reported
`complete` when the TSR is present and bound to the manifest digest; `missing`
with the reason only when none was obtained), and the hash-chained audit-log
entries for the run. **It attests posture, never compliance, and makes nothing
immutable.** The TSR's TSA signature is not re-verified here — use
`openssl ts -verify` as the bundle README describes.

```bash
nova export-retention --bundle evidence.zip --registry prod
nova export-retention --bundle a.zip --bundle b.zip --regime mifid --json
```

- `--bundle` — Evidence Bundle ZIP (repeatable, required)
- `--regime` — `17a-4` (default; `17 CFR 240.17a-4 (2022 amendment)`) or `mifid` — a version-pinned tag, not a determination
- `--registry` — read the registry's `retention-policy.yaml`, `worm.db` and legal holds from the
  locations `nova retention` and `nova hold` use: `$NOVAFABRIC_HOME/registries/<name>/`, then the
  legacy `./.novafabric/registries/<name>/` under the working directory (read, with a warning). With
  several policy copies the window is the first copy's and `deletion_mode` is `prohibited` if any
  copy says so (deletion refuses then too); with several `worm.db` files the latest lock per run wins
- `--worm-db` — read only this WORM DB instead of every `worm.db` of `--registry`
- `--worm-receipts`, `--audit-log` — supply cloud WORM receipts, override the audit log

Exit codes: `0` (rendered, including `missing` rows), `2` (unreadable/corrupt bundle, policy, hold ledger, WORM DB or receipts).

---

### nova export-adverse-action --run-id \<id\>

**Experimental** (ADR-0159 D6 / NF-278). Reads one sealed Run Capsule (by run id,
resolved in `$NOVAFABRIC_CAPSULE_DIR`, or by path) and renders the evidence a
creditor's compliance team uses to author an ECOA / Reg B adverse-action notice:
the recorded model call(s) — model ref plus SHA-256 digests of the recorded
request messages and response choices (the prompt and response text are never
copied out); the capsule's `inputs/` files, each checked against the capsule's
sealed `evidence_digests`; the recorded `facets.feature_attribution` principal
reasons **in the order and with the rank recorded — never re-ranked, re-scored or
computed**; and the capsule's NovaSeal seal, verified against the `novaseal.yaml`
profile like every export (a pinned `ca_bundle` applies; with none, the signer is not
anchored). A seal that does not verify is refused (exit 2); a seal that verifies without covering every file read is
reported `partial`. A capsule with no attribution facet reports
`principal_reasons` as `missing` with the reason; NovaFabric does not infer
reasons. **Today that row is always `missing` on schema-valid capsules:**
`feature_attribution` is not yet in the closed run-capsule facet registry
(ADR-0196 D2), and registering it is a schema change that needs its own ADR
before any producer can write it. Every recorded string the pack renders — reason
text, the attribution `method` / `producer` / `model_call_id`, and the model-call
refs / status / timestamps — is length-capped (1024 chars) and scanned against the
ADR-0009 secret rules; a match is suppressed (never rendered, listed in
`suppressed_fields`) and its row marked `partial`. A reason's `rank` must be an
integer and its `contribution` an integer or finite float; any other type (string,
boolean, list) is corrupt evidence (exit 2), never rendered. **It is evidence of what was recorded — not an
adverse-action notice, not a credit decision, and not a legal verdict**; the
output carries the CFPB line that "the model decided" or a generic reason does not
satisfy the specific-reasons duty. There is no notice text and no verdict field.

```bash
nova export-adverse-action --run-id 01KZ...
nova export-adverse-action --run-id 01KZ... --json
nova export-adverse-action --run-id 01KZ... --out aa-pack.json
```

- `--run-id` — run id or capsule directory path (required)
- `--capsule-dir` — capsule store to resolve the run id in
- `--json` — machine-readable pack on stdout
- `--out` — also write the pack JSON to a file (refused inside the capsule)

Exit codes: `0` (rendered, including `missing` rows), `2` (capsule not found; a
symlinked `capsule.yaml` / `model-calls.jsonl`; a file recorded in `evidence_digests`
that is absent, a symlink, or not a regular file; a sealed digest that does not match
the bytes on disk; malformed manifest, model-call line, or attribution facet, including
one nested deeper than the parser follows; a `.seal` that does not verify; `--out`
inside the capsule or unwritable).

---

### nova export-cat --run-id \<id\>

**Experimental** (ADR-0159 D6 / NF-280). Reads one sealed Run Capsule (by run id,
resolved in `$NOVAFABRIC_CAPSULE_DIR`, or by path) and renders a lifecycle-ordered,
self-contained agent-event trail — lifecycle stage, recorded actor identity ref and
recorded timestamps per event — as a **firm-owned, self-hosted** artifact modelled on
the SEC Rule 613 (17 CFR 242.613) Consolidated Audit Trail event lifecycle. The stage
mapping is explicit and nothing else is read:

| Stage | Capsule source | Actor identity ref |
|---|---|---|
| `origination` | `capsule.yaml` `created_at` | none recorded at run level |
| `decision` | `model-calls.jsonl` | response (else request) model ref |
| `authorization` (optional) | `tool-permission-events.jsonl`, `human_approvals.jsonl` | `authorising_identity` (+ `approval_principal`) / `approver_id` |
| `action` | `tool-calls.jsonl` | `tool_name` (+ `agent_call_id` link) |
| `disposition` | `capsule.yaml` `finished_at` + `status` | none recorded at run level |

Events are ordered by UTC-normalised recorded timestamp, ties broken by stage, stream
and line; an event without a timestamp is kept (never given a guessed time), placed
last, and its stage marked `partial`. A **missing required stage makes the trail
`partial`**; `authorization` is reported but optional (a run whose policy needed no
decision records none). No event is ever synthesised; prompt/response text, tool
arguments/results and approval rationales never reach the trail. Every rendered
recorded string is capped (1024 chars) and scanned against the ADR-0009 secret
rules — a match is suppressed and the stage marked `partial`. **It is not a CAT
submission**: no CAT technical-specification format, reporter id or event-type code;
it never connects to the CAT central repository or a plan processor and transmits
nothing.

```bash
nova export-cat --run-id 01KZ...
nova export-cat --run-id 01KZ... --json
nova export-cat --run-id 01KZ... --out cat-events.json
```

- `--run-id` — run id or capsule directory path (required)
- `--capsule-dir` — capsule store to resolve the run id in
- `--json` — machine-readable trail on stdout
- `--out` — also write the trail JSON to a file (refused inside the capsule)

Exit codes: `0` (rendered, including `missing` / `partial` stages), `2` (capsule not
found; a symlinked capsule file; a stream recorded in `evidence_digests` that is
absent or not a regular file; a sealed digest that does not match the bytes on
disk; a malformed manifest or event line, including one nested deeper than the parser
follows; an over-long field; an unparseable or offset-less timestamp; a `.seal` that does
not verify; `--out` inside the capsule or unwritable).

---

### nova export-part11 \<document\>

Render a 21 CFR Part 11 electronic-records evidence artifact — the
records/signatures elements a run recorded (signer identity, §11.50 signing
intent, DSSE signature binding, record integrity, trusted timestamp, audit
trail), each `complete` / `partial` / `missing`. **Facts, never a Part 11
call.**

```bash
nova export-part11 part11.json --json
```

- `<document>` — JSON: `{capsule_root, elements: {name: ref}, partial: {name: reason}}`

Each element ref must be a non-empty string. A `null` or blank ref is refused (exit 2); leave
the element out when there is no evidence. The element names are `signer_identity`,
`signing_intent`, `signature_binding`, `record_integrity`, `trusted_timestamp` and
`audit_trail`. Another name in `elements` or `partial`, or another top-level key, is refused
(exit 2).

---

### nova export-rai-scorecard \<document\>

Render a Responsible-AI coverage scorecard — presence of evidence per
dimension (`supported` / `partial` / `unsupported` / `not_applicable`),
**never a score**: no threshold, no fair/unfair or pass/fail label.

```bash
nova export-rai-scorecard rai.json --json
```

- `<document>` — JSON: `{evidence: {dimension: [ref]}, not_applicable[], partial[]}`

Refs, `not_applicable` and `partial` must be lists of non-empty strings. A bare string, an
object or a blank entry is refused (exit 2). The dimensions are `fairness`, `transparency`,
`accountability`, `privacy`, `safety_robustness`, `human_oversight`, `accessibility` and
`sustainability`. Another name in `evidence`, `not_applicable` or `partial`, or another
top-level key, is refused (exit 2).

---

### nova export-public-annex-viii \<document\>

Render a DRAFT EU AI Act Annex VIII / Art. 71 public-database entry from
sealed evidence + operator declarations. Each field is either
`capsule_evidence` (a digest/ref into the sealed capsule — never the raw
value) or `operator_declared` (the operator's public declaration).

```bash
nova export-public-annex-viii entry.json --json
```

- `<document>` — JSON: `{capsule_root, capsule_evidence{}, operator_declared{}}`.
  A field whose entry is `null` or blank is not backed: it is listed in
  `unmapped_required`, or the next source (`operator_declared`) is used.

---

### nova export-transparency-register \<document\>

Render a DRAFT algorithm-register record from sealed evidence + operator
declarations, crosswalked to a public register shape.

```bash
nova export-transparency-register reg.json --standard atrs
nova export-transparency-register reg.json --standard amsterdam --json
```

- `<document>` — JSON: `{capsule_root, capsule_evidence{}, operator_declared{}}`
- `--standard TEXT` — register shape: `atrs` | `amsterdam` | `helsinki` (default: `atrs`)
- A field whose entry is `null` or blank is not backed: it is listed in
  `manual_completion_required`, or the next source (`operator_declared`) is used.

---

### nova export-public-disclosure \<document\>

Render a DRAFT public-sector disclosure record from supplied references.

```bash
nova export-public-disclosure disclosure.json --json
```

- `<document>` — JSON: `{authority_ref, agent_ref, decision_scope, human_oversight_ref, capsule_refs[], system_card_ref?}`

---

### nova export-foia \<document\>

Render a DRAFT FOIA/public-records decision export from a decision's ordered
record index + redaction claims (each redaction a salted digest plus the
**claimed** statutory `exemption_ref`).

```bash
nova export-foia foia.json --json
```

- `<document>` — JSON: `{decision_ref, record_index[], redactions[{digest, exemption_ref}]}`

---

### nova export-whistleblower \<document\>

Render a source-protecting whistleblower attestation over a sealed bundle. The
`content_digest` and `authenticity_attestation` are copied from `<document>` as given: no
bundle is opened and no signature is checked (verify the bundle with `nova verify
<bundle>.zip`). The output says so, and `--json` carries `evidence_basis:
"operator_asserted"` (ADR-0197), as does `POST /api/compliance/export/whistleblower`.

```bash
nova export-whistleblower wb.json --json
```

- `<document>` — JSON: `{content_digest, authenticity_attestation, anonymity_set_ref?}`

---

### nova export-citizen-explanation \<document\>

Render a plain-language, subject-facing decision explanation.

```bash
nova export-citizen-explanation cit.json --json
```

- `<document>` — JSON: `{decision_ref, factors[], human_involvement, contest_channel_ref?, logic_summary_ref?}`

---

### nova export-public-incident \<document\>

Render a DRAFT public-interest incident summary from a sealed incident.

```bash
nova export-public-incident incident.json --json
```

- `<document>` — JSON: `{incident_ref, public_summary?, affected_scope?, remediation_ref?}`

---

### nova export-election-disclosure \<document\>

Render an election/democratic-process content-provenance disclosure —
**records, never judges**. Binds a provenance receipt (e.g. NF-094 / C2PA /
SynthID) by digest.

```bash
nova export-election-disclosure elec.json --json
```

- `<document>` — JSON: `{content_ref, provenance_receipt_ref, disclosure_label, capsule_refs[]}`

---

### nova export-accessibility-claim \<document\>

Render a declared accessibility-conformance claim — **a declared claim, never
a guarantee**.

```bash
nova export-accessibility-claim a11y.json
nova export-accessibility-claim a11y.json --standard en_301_549_v4_1_1 --json
```

- `<document>` — JSON: `{declared_standard?, audit_digest?, export_format_check?}`
- `--standard TEXT` — declared standard (`wcag_2_2_aa` | `en_301_549_v4_1_1`); overrides the document

---

### nova export-control-attestation \<document\>

Render a governance-control attestation pack — **presents evidence, never
certifies**.

```bash
nova export-control-attestation ctrl.json --json
```

- `<document>` — JSON: `{capsule_root, catalog: [{control_id, evidence_kind?}], present_evidence{}, declared[]}`

Exit codes: `0` rendered; `2` the document is missing, not UTF-8, not valid JSON (including a
number too long or nesting too deep to parse), or not the expected shape.

---

### nova insurance

Risk-transfer evidence over `facets.risk_transfer` (ADR-0170 P2; `insurability` P4). **experimental.** Records
evidence — it **never** assigns fault, decides coverage, adjudicates a claim, or pays out. Every
output (rich or `--json`) carries the in-mission-boundary line: *evidence supports, never
determines, an insurance or legal outcome*. Read-only unless `--write` is passed, which merges the
recorded object into `capsule.yaml` after validating the whole facet (atomic replace; a
symlinked `capsule.yaml` or capsule directory is refused). A NovaSeal-sealed capsule (`.seal/`
present) is refused with exit `2` unless `--force-unseal` is also passed, which writes anyway
and warns that the existing seal no longer verifies and must be re-issued. `insurability` (NF-390,
ADR-0170 P4) is **experimental** and read-only — it has no `--write`. The other sub-commands
ADR-0170 names (`features`, `loss bind`, `subrogation`) are **planned** — not yet implemented.

#### nova insurance liability show --capsule \<capsule\>

NF-383 liability-attribution chain: ordered `{role, party_ref, acted_as_ref, basis_ref,
contribution_marker}` — records **who was attributed**, never who is at fault. `role` ∈ principal |
deployer | operator | vendor | model_provider | integrator | agent | third_party;
`contribution_marker` ∈ recorded | disputed | none (`recorded`/`disputed` must name a
`basis_ref`). References are `sha256:` digests; `acted_as_ref` must name another chain member (no
dangling, self or cyclic edges); fault/verdict/payout-shaped keys are rejected.

```bash
nova insurance liability show --capsule 01HX...                          # read the recorded chain
nova insurance liability show --capsule 01HX... --chain chain.json --write
```

Options: `--chain PATH` (declared chain JSON — a list or `{liability_chain: [...]}`), `--write`
(requires `--chain`), `--force-unseal` (with `--write`, see above), `--json`.

#### nova insurance sla verify --capsule \<capsule\> --sla \<terms.json\> --observed \<decimal\>

NF-384 SLA/warranty breach: compares the observed value to the **declared** commitment
`{metric, operator (lt|lte|gt|gte|eq), threshold, window, unit?}` and records `breach` (the
commitment did not hold) with both figures as exact decimals. `sla_ref` is the sha256 of the terms
file. Numeric condition only — no remedy, service credit or damages; distinct from ADR-0146 cost
showback.

```bash
nova insurance sla verify --capsule 01HX... --sla sla.json --observed 99.2 --evidence-ref sha256:<hex>
```

Options: `--evidence-ref` (repeatable `sha256:` digest), `--write`, `--force-unseal`, `--json`.

#### nova insurance coverage check --capsule \<capsule\> --exclusions \<set.json\> --facts \<facts.json\> --event-kind \<kind\>

NF-386 exclusion-aware coverage trigger: records `covered_event_kind`, `trigger_facts` (digests),
`exclusion_set_ref` (sha256 of the declared set, e.g. ISO CG 40 47), `matched_exclusions` (declared
exclusions whose declared fact markers are present among the observed facts — possibly empty), and
optional `parametric_conditions` (observed value vs declared parametric threshold; unobserved terms
are recorded as *not observed*). It **never** decides whether the policy responds.

```bash
nova insurance coverage check --capsule 01HX... --exclusions cg4047.json --facts facts.json \
    --event-kind erroneous_output --json
```

Options: `--write` (persist `coverage_trigger` into `capsule.yaml`), `--force-unseal`, `--json`.

`--exclusions`: `{exclusions: [{exclusion_id, fact_markers[]}], parametric_triggers?: [{metric,
operator, threshold, unit?}]}`. `--facts`: `{trigger_facts: [{fact_ref, marker}], observations?:
{metric: value}}`.

Exit codes (all three): `0` recorded — a breach or a matched exclusion is a recorded fact, not a
failure; `2` input error — unknown capsule, unreadable/oversize (1 MiB cap)/malformed input, a key the
document shape above does not list (in `--chain`, `--sla`, `--exclusions` or `--facts`, so a misspelt
key is not silently dropped), a non-finite
figure (NaN/inf), a non-digest reference, or a determination-shaped
field. JSON numbers in the input files are parsed as exact decimals.

#### nova insurance insurability --capsule \<capsule\> --map \<coverage-map.json\>

**experimental** (ADR-0170 P4, NF-390). Maps each recorded risk signal to `affirmative | silent |
excluded | unknown` against a coverage map someone **declared**, and prints the record
`{coverage_map_ref, classifications: [{signal, class, basis_ref?, clause_ref?, evidence_refs}]}`.
It **never** decides insurability or coverage:

- A signal the map names gets the class the map declares, copied. `basis_ref` is the sha256 of
  that map entry as canonical JSON (keys sorted, no spaces, ASCII: `{"class":…,"clause_ref":…,
  "signal":…}`), so anyone with the map can check it; a declared `clause_ref` is carried through.
- A signal the map does not name is `unknown`, with no `basis_ref`. `unknown` is **not** the
  coverage term *silent* (a policy that neither grants nor excludes a peril) — only the map's
  author can declare that. A map may not declare `unknown` itself.
- `coverage_map_ref` is the sha256 of the exact `--map` file bytes.

Signals come from `--signals` when given. Otherwise they are the capsule's recorded NF-381 loss
features (`facets.risk_transfer.actuarial.loss_features`) that record an occurrence: `count` above
zero, or a `value_digest` with no count. A recorded zero is not a signal. No signals means *not
recorded*, never *no risk*. Read-only: nothing on disk changes (`facets.risk_transfer` has no
`insurability` field yet).

```bash
nova insurance insurability --capsule 01HX... --map coverage-map.json
nova insurance insurability --capsule 01HX... --map coverage-map.json --signals signals.json --json
```

`--map`: `{label?, entries: [{signal, class (affirmative|silent|excluded), clause_ref?}]}` — at
least one entry, at most 256, each signal once. `--signals`: `{signals: [{signal,
evidence_refs?}]}` or a bare list — at most 256 signals, each once, at most 64 `sha256:` evidence
refs each. Signals are lower-case labels (`[a-z0-9][a-z0-9_.:-]{0,63}`). Unknown keys are refused
in both files, so a misspelt key cannot turn every signal `unknown`. `--json` adds
`signal_source` (`declared` or `capsule_loss_features`) and `class_counts`.

Exit codes: `0` recorded (`excluded` and `unknown` are recorded facts, not failures); `2` input
error — unknown capsule, unreadable/oversize (1 MiB cap)/malformed or too deeply nested JSON, an
unknown key, a duplicate signal, a map entry declaring `unknown`, a non-digest reference, or a
malformed recorded loss feature.

The Python API (`novafabric.risk_transfer`) also offers `verify_insurability(record, map_bytes)`.
It answers `verified: true` only when the map digest matches, the map parses, the record
classifies at least one signal, and every classification re-derives from the map. Otherwise it
returns `verified: false` with coded failures (`record_invalid`, `map_ref_mismatch`,
`map_invalid`, `nothing_to_verify`, `classification_mismatch`) and never raises.

---

### nova jobs (experimental, ADR-0242)

Durable background jobs: the store the job service writes at `$NOVAFABRIC_JOBS_DB`, else
`$NOVAFABRIC_HOME/jobs.db` (today it holds `nova server` replay jobs). `list` and `status` are
**read-only**: the file is opened with SQLite `mode=ro` and never created, so listing a home that never
ran a job leaves no empty database behind. `cancel` is the only command that writes, and it never
creates the file either. The `/v0/jobs` routes and `job.*` events are **planned** (ADR-0242 D5), not
implemented.

#### nova jobs list [--state STATE] [--kind KIND] [--tenant ID] [--limit N] [--json]

Jobs newest first. `--state` is one of `queued`, `running`, `succeeded`, `failed`, `cancelled`;
`--limit` is 1-1000 (default 100) and a list cut short says so (`"truncated": true` in JSON).

```bash
nova jobs list --state failed --kind replay
nova jobs list --json
```

Exit codes: `0` listed, including no database (reported as such; JSON `"store": "absent"`); `1` the
database exists but cannot be read (not SQLite, no `jobs` table, a row that does not parse), never an
empty list in its place; `2` usage error.

#### nova jobs status \<job_id\> [--json]

One job: state, attempt/max attempts, lease, payload, result and error. Exit `1` when the job or the
database does not exist, or the database cannot be read.

#### nova jobs cancel \<job_id\> [--yes] [--json]

Cancels a `queued` or `running` job through the store's guarded cancel. A queued job never starts. A
running job is marked `cancelled` and its worker's late result is dropped, but **the worker is not
signalled**: work already in progress may still complete its side effects. Asks for confirmation
unless `--yes`.

```bash
nova jobs cancel 01HXAMPLEJOBID
nova jobs cancel 01HXAMPLEJOBID --yes --json   # {"outcome": "cancelled" | "already_cancelled" | "refused", "job": {...}}
```

The job is checked read-only first, so a file that is not a readable job store is refused and left
untouched. Exit codes: `0` cancelled, or already cancelled (nothing changed); `1` the job or the
database does not exist or cannot be read, the job had already `succeeded` or `failed` (including
finishing between the check and the cancel), or the answer to the prompt was no. The cancel is not
written to the audit log; `job.*` lifecycle events are planned.

---

## Compliance commands — full reference

This section consolidates all compliance-related CLI surfaces. Commands are labeled per
the docs honesty rule: **works today**, **planned** (implementation in progress or
scheduled for v0.26.x), or **future** (ADR accepted, implementation not yet scheduled).

### Already implemented — works today

| Command | Regulation | Version |
|---|---|---|
| NovaSeal signing intent (DSSE `intent` field; Python API, no CLI flag — see below) | FDA 21 CFR Part 11 §11.50 | v0.12.15+ |
| `nova export-annex-iv <capsule_dir>` | EU AI Act Annex IV (Reg. 2024/1689 Art. 11) | v0.15.0 |
| `nova export-nis2 <capsule_dir>` | NIS2 Directive Art. 23 (Phase 1/2/3) | v0.15.0 |
| `nova subject-proof <subject_id>` | GDPR Art.17 HMAC subject lookup | v0.15.0 |
| `nova audit coverage` | Multi-profile control coverage scoring | v0.16.0 |
| `nova audit bundle` | ZIP export of full audit report | v0.16.0 |
| `nova audit verify` | AuditReport schema check (the report is unsigned) | v0.16.0 |
| `nova classify run` | EU AI Act / NIST RMF / OMB M-24-10 risk tier | v0.16.0 |
| `nova verify <capsule>` | DSSE + RFC 3161 TSR + Merkle log verification | v0.10.0+ |
| `nova export-ropa <capsule_dir>` | GDPR Art.30 Records of Processing Activities (cap-007) | v0.25.1 |
| `nova export-aibom <capsule_dir>` | CycloneDX 1.7 AI-SBOM / ML-BOM (cap-008); default output `aibom.json` | v0.25.1 |
| `nova aibom status` | AI-SBOM coverage: the date CRA SBOM duties apply (2027-12-11), format, per-capsule coverage | v0.35.0 |
| `nova aibom generate [--all] [--force]` | Per-deployment automation: generate/refresh `aibom.json` for one or all capsules | v0.45.0 |
| `nova export-nist-rmf <capsule_dir>` | NIST AI RMF 1.0 quantitative risk report (cap-009) | v0.25.1 |
| `nova assure <capsule_dir>` | OWASP LLM Top 10 (2025) evidence checks — exit 1 on failure or an unmet `--require` (E-10) | v0.25.1 |
| `nova mcp scan <manifest>` | OWASP LLM supply-chain risk scanner for MCP manifests (E-9) | v0.25.1 |

#### Signing intent (FDA 21 CFR Part 11 §11.50)

Every NovaSeal DSSE envelope can carry a declared signing intent per FDA 21 CFR
Part 11 §11.50. The intent is set through the Python API —
`NovaSeal.seal(manifest, intent=SigningIntent.REVIEWED)` (default: `authored`;
`intent=None` omits it); there is no `--intent` CLI flag. The CLI maker-checker
path is `nova seal propose` → `nova seal approve`:

```bash
nova seal propose <capsule-id> \
  --key signer.pem \
  --cert signer_cert.pem \
  --justification "FDA §11.50 review approved — all eval gates green"
```

Signing intents are expressed via the `SigningIntent` enum (`src/novafabric/trust/novaseal/envelope.py`):

| Intent | Meaning (FDA §11.50 mapping) |
|---|---|
| `approved` | Approval signature (§11.50(a)(1)) |
| `reviewed` | Review signature (§11.50(a)(2)) |
| `authored` | Authorship signature (§11.50(a)(3)) |
| `witnessed` | Witnessed signature |
| `verified` | Verification / QA signature |

Since ADR-0309 the intent is signed: it is written into the sealed payload under the
reserved `_novaseal.signing_intent` key (so the DSSE signature covers it) and repeated
as the signature entry's `intent` label. `nova verify` reports the intent only when the
signed copy is present and agrees with the label (`signing_intent_status: signed`). A seal
made before ADR-0309 carries only the unsigned label and reports `label-only` with no
intent; a label that contradicts the signed value means it was edited after signing, and
verification fails.
The five-check SoD verifier (exit codes 3–7) enforces the separation-of-duties
required by FDA §11.50(b).

#### nova seal sign --backend sigstore

**works today** — Keyless Sigstore signing (ADR-0071, v0.44.0). Produces a Sigstore
Bundle v0.3 using an ephemeral OIDC-bound certificate and Rekor v2 transparency log
inclusion. Requires `pip install novafabric[sigstore]`.

```bash
nova seal sign manifest.json --backend sigstore --capsule-id 01HX...
nova seal sign manifest.json --backend sigstore --capsule-id 01HX... --home /data/nova
```

Options:
- `--backend [local|sigstore]` — signing backend (default: `local`; `sigstore` requires `novafabric[sigstore]`). `local` is **not implemented** in `nova seal sign`: it exits `2` and signs nothing — seal with `nova capture` (when `novaseal.yaml` exists) or `nova seal propose`. Releases up to v0.107.0 exited `0` there, so a `nova seal sign … && publish` script published an unsigned manifest.
- `<capsule_manifest>` (required) — path to a capsule manifest JSON file, or an inline JSON string
- `--capsule-id TEXT` — capsule ID for bundle storage (default: SHA-256 of the manifest)
- `--home PATH` — `NOVAFABRIC_HOME` override for bundle storage path

Bundles stored at `$NOVAFABRIC_HOME/sigstore/<capsule_id>.bundle.json`.
Verify with `nova verify --backend sigstore --capsule-id <id>`.

The signature covers the capsule's manifest alone. Both commands also say what the capsule itself
shows: whether its seal verifies (`not checked` when it has none), and `capture_incomplete` or
`capture_tampered`. `nova verify --backend sigstore` exits `1` on a failed seal or either flag.
`nova seal sign` prints them and still signs (a seal that fails verification is refused first).

A manifest file that sits in a capsule whose seal fails verification (for example,
edited after sealing) is refused: the command exits `2`, says nothing was signed and
contacts no one, as the dashboard's sign route does (`409`). A capsule with no seal is
still signed.

**Note:** The `sigstore` SDK looks for an ambient identity (GitHub Actions, GCP,
Buildkite, GitLab, CircleCI) at sign time, and `nova seal sign` opens a browser
sign-in when there is none. The dashboard server never does: its sign route needs
an ambient credential. Not suitable for
air-gapped HPC environments (use `--backend local` with RFC 3161 instead). With
`NOVA_CAPTURE_LEVEL=air_gapped` this command, and the dashboard's sign route, sign
nothing and connect to nothing (exit `1`).

---

#### nova pii erase \<subject_id\>

**experimental** (ADR-0069, ADR-0314) — Destroys the AES-256-GCM DEK for a data subject.
PII captured with [`nova capture --pii-subject <id>`](#nova-capture-cmd) is encrypted under
that DEK, so after erasure it is permanently unreadable. The Python reader in
`novafabric.pii.envelope` renders it as `[erased]`; `nova diff`, `nova search`, the API and the
dashboard display the stored `[NFPII:v1:…]` token unchanged (no surface decrypts envelopes yet). PII in capsules captured **without** `--pii-subject` is not encrypted and is
not affected. Writes an `ErasureReceipt` (immediate) or
`ErasureDeferredReceipt` (Art.17(3)(b) retention window still active).

**Legal holds win (GDPR Art.17(3)(e)).** While any legal hold is active
(`nova hold create` or `POST /api/holds`, in any registry; a damaged hold
ledger counts as a hold), the DEK is **not** destroyed: the command writes an
`ErasureHeldReceipt` (`outcome: held`, `dek_retained: true`, the active `holds`, and each
associated capsule under `held_capsules` with its hold ids) and exits `3`. One DEK protects
all of a subject's capsules and holds are registry-global today, so nothing is erased while a
hold is active — repeat the request after release. There is no override flag. Every outcome
(completed, deferred, held) is appended to the audit log as an `erasure.request` event carrying
the subject's SHA-256 only.

```bash
nova pii erase "user@example.com"
nova pii erase "user@example.com" --output receipt.json
nova pii erase "user@example.com" --retention-months 6
```

Options:
- `--output, -o PATH` — path to write the `ErasureReceipt` JSON (default: stdout; status lines go to stderr, so
  `nova pii erase X > receipt.json` is a valid receipt)
- `--capsule-dir PATH` — search for redaction manifests here (default: where `nova capture` writes — `$NOVAFABRIC_CAPSULE_DIR`, else `$NOVAFABRIC_HOME/capsules/`; before 2026-10-23 the env var was ignored, so an erasure in the Docker layout scanned an empty directory)
- `--retention-months INT` — Art.17(3)(b) retention window in months (default: `NOVA_AI_ACT_RETENTION_MONTHS`, else `6`, the AI Act's log floor under Art. 19(1) / Art. 26(6); a value of that variable that is not a whole number from 0 to 1200 erases nothing). A provider may pass `120`, the Art. 18(1) period for the provider's *documentation*; that is not a log-retention duty

Exit codes: `0` (erased or deferred; receipt written), `1` (subject not found or error),
`3` (held by a legal hold — nothing erased; `ErasureHeldReceipt` written).

The outcome cannot be undone, so its two records never depend on each other. If `--output`
cannot be written (an existing directory, a read-only location), the receipt goes to stdout
instead; if the `erasure.request` audit event cannot be appended, an error says so. Either
failure exits `1` after the outcome is reported, never with a traceback — read the receipt on
stdout for what happened to the DEK. Before this fix, an unwritable `--output` crashed after the
DEK was destroyed and left neither a receipt nor an audit event.

`capsule_ids_affected` (and a held receipt's `held_capsules`) lists the capsules whose redaction
manifest references the subject, matched by the subject's HMAC under `NOVA_PII_PEPPER`. Without the
pepper the subject's capsules cannot be identified and the list is empty (a warning says so); the
erasure itself is unaffected. Before this release every capsule with a redaction manifest was listed,
other subjects' included.

A completed erasure's receipt and its `erasure.request` audit entry carry `dek_fingerprint`:
a domain-separated SHA-256 of the destroyed key, never of the subject. `nova restore` uses it
to destroy the same key again if a backup taken before the erasure brings it back.

Scope: single data subject. Requires DEK store at `$NOVAFABRIC_HOME/dek.db`.

#### nova pii erasure-queue list

**experimental** (ADR-0210 P2, new in v0.111.0) — List the persisted GDPR erasure requests in
`$NOVAFABRIC_HOME/erasure.db`, newest first: the CLI mirror of
`GET /api/compliance/erasure/status`. The queue is written by the dashboard's erasure flow
(`POST /api/compliance/erasure/request`); **`nova pii erase` does not use it**, so its
erasures are not listed (its receipt is what it wrote).

Read-only: the database is opened with SQLite `mode=ro` and is never created. Subjects
appear only as the first 12 hex of their SHA-256 (ADR-0210 D1); `--subject` is matched in
the database and never printed. `--json` leaves out each row's receipt body, which carries
the plaintext subject, and keeps `receipt_sha256`.

```bash
nova pii erasure-queue list
nova pii erasure-queue list --state FAILED
nova pii erasure-queue list --subject "user@example.com" --json
```

Options:
- `--subject ID` — only requests for this exact subject id
- `--state {PENDING,COMPLETED,DEFERRED,FAILED,HELD}` — only requests in this state
- `--limit N` — newest requests to show, `1`–`10000` (default `200`). When more match, the
  table says so and the JSON carries `"truncated": true`
- `--json` — `{"queue": "present"|"absent", "path", "count", "truncated", "requests": [...]}`

Exit codes: `0` (listed, including no match, and when no queue exists — reported as
`"queue": "absent"`, nothing created), `1` (`erasure.db` exists but is not a readable queue:
not a SQLite database, no `erasure_requests` table, or a row that does not parse — never an
empty list in its place), `2` (usage error).

#### nova pii status \<capsule_id\>

**works today** — Show PII encryption status for a capsule — which fields are encrypted,
which subjects have active DEKs, and which have been erased (crypto-shredded, ADR-0069).
Read-only and local-first: correlates the capsule's `redaction_manifest.json` against
the DEK store at `$NOVAFABRIC_HOME/dek.db` without creating or modifying either.
Subjects appear only as HMACs — no key material or plaintext PII is ever shown.

```bash
nova pii status 01HXAMPLECAPSULEID                  # resolve by capsule ID
nova pii status ~/.novafabric/capsules/01HX.../           # or by capsule directory path
nova pii status 01HXAMPLECAPSULEID --json           # machine-readable PIIStatusReport
NOVA_PII_PEPPER=secret nova pii status 01HX...      # pepper enables DEK correlation
```

Options:
- `--capsule-dir PATH` — directory scanned for the capsule's `redaction_manifest.json` when a bare capsule ID is given (default: where `nova capture` writes — `$NOVAFABRIC_CAPSULE_DIR`, else `$NOVAFABRIC_HOME/capsules/`; before 2026-10-23 the env var was ignored)
- `--json` — emit the status report as JSON instead of human-readable text

Per-subject `dek_state`:
- `active` — a live DEK exists; ciphertext is still recoverable by the key holder
- `erased` — no DEK exists (crypto-shredded via `nova pii erase`, or `dek.db` absent)
- `unknown` — `dek.db` is present but `NOVA_PII_PEPPER` is not set, so manifest HMACs cannot be correlated; **or** `dek.db` holds live DEKs and none of them matches any subject of this capsule — the pepper may be wrong (rotated, mistyped, another deployment's), so absence of a match is not taken as erasure. Releases up to v0.107.0 reported `erased` here, an erasure confirmation for data that was still decryptable.

Exit codes: `0` (report produced — including capsules with no redaction manifest), `1` (capsule not found or manifest unreadable, including one that is not UTF-8). When a bare ID is resolved by scanning `--capsule-dir`, a `redaction_manifest.json` that is not a UTF-8 JSON object (a workload's own file under `outputs/`, for example) is skipped. Releases up to v0.110.0 stopped with a traceback on either.

Scope: single capsule. Works without a DEK store and without `NOVA_PII_PEPPER` (degrades honestly as above).

#### nova export-rocrate \<capsule_dir\>

Export a Run Capsule as a FAIR-compliant RO-Crate v1.1 research object (ZIP archive).

**works today** — implemented in v0.32.0.

```bash
nova export-rocrate ~/.novafabric/capsules/01HX.../
nova export-rocrate ~/.novafabric/capsules/01HX.../ --output ./out.rocrate.zip
```

A capsule whose `.seal` does not verify is refused (exit `1`, no archive; the dashboard API
answers `409`). An unsealed capsule exports as before.

Options:
- `--output, -o PATH` — output ZIP file path (default: `<capsule_dir>.rocrate.zip` next to the capsule dir)

A capsule holding a symbolic link anywhere is refused (exit 1, no archive written); the export
never follows a link. See [Concepts](concepts.md#links-inside-a-capsule-are-never-followed-works-today).
A capsule holding a top-level `ro-crate-metadata.json` is refused the same way: that name is the
crate's own metadata, and a second member of it would replace the metadata NovaFabric writes.

#### nova export-rocrate-science --capsule \<capsule\>

Export a science capsule as a FAIR **Workflow-Run-RO-Crate science profile** (ADR-0164 NF-324).

**experimental** — ADR-0164 P2. Composes over the `nova export-rocrate` carrier (NF-040): the
carrier's RO-Crate 1.1 file set is kept, and the Workflow Run Crate 0.5 entities are added — a
W3C-PROV-aligned `CreateAction`, the reproducibility-receipt digests and seeds as
`PropertyValue`s, the hypothesis→claim DAG (with `isBasedOn` parent edges), and the sealed
science root as an `identifier`. Byte-deterministic when the capsule carries a timestamp.

```bash
nova export-rocrate-science --capsule ~/.novafabric/capsules/01HX.../ --out ./crates
nova export-rocrate-science --capsule 01HX... --orcid 0000-0002-1825-0097 --ror 03yrm5c26 --json
```

Writes `<run_id>.science.rocrate.zip` and `<run_id>.fair-binding.json` into `--out` (a
`run_id` that is not one plain file name, or a link at either output name, is refused with exit
1 and nothing written; each file is written to a new file and renamed into place) (the NF-324
`fair_binding` record: profile URIs, `rocrate_digest`, `prov_alignment: "w3c-prov"`,
`sealed_root`, `receipt_root`, persistent identifiers, `unbound`, `verdict: null`).

Options:
- `--capsule TEXT` — capsule directory or run id (required)
- `--out PATH` — output directory (default: the capsule's parent directory)
- `--profile process-run-crate|workflow-run-crate` — default: `workflow-run-crate` when the receipt declares a `workflow_digest`, else `process-run-crate`. `provenance-run-crate` is **planned**.
- `--doi TEXT`, `--orcid TEXT` (repeatable), `--ror TEXT` (repeatable) — persistent-identifier references (ORCIDs become `contributor`, never `author`)
- `--json` — print the `fair_binding` record

Exit codes: `0` exported; `1` refused — no `science_provenance` facet, a tampered receipt, a
workflow profile with no declared workflow, a malformed DAG, or a capsule entry the
`export-rocrate` carrier refuses (a symbolic link); `2` usage error.
Every output carries the in-mission-boundary line: NovaFabric records and exports provenance;
it never runs experiments or adjudicates scientific validity.

#### nova science receipt build|verify --capsule \<capsule\>

Computational-**reproducibility receipt** (ADR-0164 NF-323). **experimental** — ADR-0164 P2.

`build` binds the environment digest, seed(s), input-data digest, code digest and optional
workflow digest — plus the declared `determinism_class` and, when the science facet records
one, the sealed capsule root — under one `bound_root`. Components not supplied are named in
`receipt_incomplete`, never fabricated. `verify` recomputes the root offline and checks the
declared incompleteness. When the receipt and the science facet both record a capsule root, the
two must be equal (`capsule_root_matches`); when either records none, it is not compared.
Record-only: nothing is re-executed and `reproducible_in_fact` is
always `null`. The `determinism_class` is **declared by the operator, not measured**: a receipt
stores it as `determinism_basis: declared` (optional; receipts stored before the field read and
verify unchanged), `verify` reports `determinism_basis` and `determinism_measured: false`, and a
verified receipt shows the recorded digests are intact, not that the run reproduces.

```bash
nova science receipt build --capsule 01HX... --env sha256:<hex> --data sha256:<hex> \
    --code sha256:<hex> --seed 1337 --seed 42 --determinism statistical --write
nova science receipt verify --capsule 01HX... [--strict] [--json]
```

`build` options: `--env`, `--data`, `--code`, `--workflow` (each `sha256:<64 hex>`), `--seed INT`
(repeatable, ordered), `--determinism bitwise|statistical|nondeterministic|undeclared` (your own declaration; never checked),
`--write` (persist into `capsule.yaml` under `facets.science_provenance.reproducibility_receipt`;
atomic replace, symlinked `capsule.yaml` refused), `--force-unseal` (with `--write`: rewrite a
NovaSeal-sealed capsule — refused with exit `2` otherwise — and warn that its seal no longer
verifies and must be re-issued), `--json`.

With `--write` but no digest, no seed and no declared `--determinism` class there is nothing to
record: `capsule.yaml` is not rewritten, a receipt already in it stays as it was, and the command
says so (on stderr with `--json`) and exits `0`.

Exit codes: `0` ok; `1` (`verify`) root mismatch (the receipt's own, or the capsule root it
names), misreported incompleteness, malformed or absent receipt — or `--strict` with an incomplete receipt; `2` usage error (unknown capsule,
malformed digest or seed).

#### nova science lab show|verify --capsule \<capsule\>

Declared **lab-experiment provenance** (ADR-0164 NF-322). **experimental** — ADR-0164 P3.

`nova science lab show` prints `facets.science_provenance.lab_experiment` — `lab_kind`
(`self_driving | cloud_lab | manual | simulation`), `protocol_ref`, `instrument_refs`, `run_id`,
`sim_to_real` (`sim | real | hybrid`), `outcome_digest`, optional `started_at` / `node_ref` — and
how many instrument records the capsule carries. `nova science lab verify` checks offline, and
fails closed, that: every `instrument_ref` resolves to an instrument record; no referenced
instrument was calibrated after the experiment (experiment time is `started_at`, else the
capsule's `created_at`; unknown fails); the experiment and instrument digests re-derive; a
`simulation` is not declared `real`; an optional `node_ref` names an `experiment_design` /
`experiment_run` node of the NF-321 lineage; and an optional `capsule_root` equals the science
root the facet records (`capsule_root_matches` in `--json`; `null` = not compared, when either
root is absent). Declarations only — NovaFabric never dispatches to
or controls a lab and never reads instrument telemetry (`controls_lab: false`,
`reads_telemetry: false`, `verdict: null`).

```bash
nova science lab show --capsule 01HX... [--json]
nova science lab verify --capsule 01HX... [--json]
```

The blocks are written by the library API (`novafabric.science.lab.build_lab_experiment`,
`build_instrument_record`, `attach_lab`); there is no `build` subcommand.

Exit codes: `0` ok; `1` (`verify`) a failed check or an absent block — and for every
subcommand a malformed block (unknown `lab_kind`, malformed digest, a telemetry / raw-data /
credential-shaped field); `2` usage error (unknown capsule).

#### nova science instrument show --capsule \<capsule\>

Declared **instrument / calibration provenance** (ADR-0164 NF-329). **experimental** — ADR-0164 P3.

Prints each `facets.science_provenance.instrument_provenance[]` record — `instrument_id`,
`instrument_class`, `firmware_digest`, `calibration_ref` (digest of the calibration record,
never the record), `calibration_timestamp`, `manufacturer_ref`, and the `record_digest` a lab
experiment's `instrument_refs` point at. Add `--json` for machine output. Exit `0` shown (or
none recorded); `1` malformed block; `2` unknown capsule.

#### nova lineage export-prov \<capsule_dir\>

Export a W3C PROV provenance graph from a capsule's `lineage.jsonl`, as PROV-JSON
(default) or PROV-N text — both serializations of the same graph.

**works today** — PROV-JSON since v0.32.0; PROV-N added (ADR-0176).

```bash
nova lineage export-prov ~/.novafabric/capsules/01HX.../
nova lineage export-prov ~/.novafabric/capsules/01HX.../ --output prov.json
nova lineage export-prov ~/.novafabric/capsules/01HX.../ --format prov-n -o prov.provn
```

Options:
- `--format, -f {prov-json,prov-n}` — serialization (default `prov-json`)
- `--output, -o PATH` — output path (default: `<capsule_dir>/prov.json` or `prov.provn`;
  a sealed capsule needs a path outside it)

#### nova export-hipaa-proof \<capsule_dir\>

**works today** — Export a HIPAA Safe Harbor (§164.514(b)) de-identification
proof artifact for a capsule, documenting which of the 18 identifier categories
were **redacted** (a redaction manifest records it) and which are **not assessable**.
The exporter reads the capsule's redaction-evidence files, never its captured content, so
it never states that an identifier is absent: `not_present` (and `present_unredacted`) are
reserved for a scan of the content (**planned**). Releases up to v0.107.0 reported every
category without redaction evidence as `not_present` — including for a capsule whose
prompts held a name, an SSN and an email.
A redaction-evidence file that is present but cannot be used (a link, a special or over-size
file, not UTF-8, not JSON, not an object, or a section that is not a list) is listed in the
proof's `unreadable_files` and sets `evidence_status` to `incomplete`; with every file read it
is `complete`. `evidence_status` says whether the evidence was read, never whether Safe Harbor
is met.

The proof is written over a capsule whose `.seal` fails verification too (exit `0`, with a
warning): `seal_status` and `seal_reason` sit at its top, and every identifier carries
`evidence_source: unverifiable` and a `reason`.

**DISCLAIMER:** This is a technical evidence artifact only. It is NOT legal
advice, NOT a compliance certification, and does NOT guarantee Safe Harbor
legal sufficiency.

```bash
nova export-hipaa-proof ~/.novafabric/capsules/01HX.../                           # writes hipaa-proof.json in capsule dir
nova export-hipaa-proof ~/.novafabric/capsules/01HX.../ --output hipaa-proof.json
```

Options:
- `--output, -o PATH` — path to write the proof JSON (default: `<capsule_dir>/hipaa-proof.json`;
  a sealed capsule needs a path outside it)

#### nova export-aibom \<capsule_dir\>

Export an AI Bill of Materials (AIBOM) using CycloneDX ML-BOM 1.7 (ECMA-424 2nd Edition). It can be an
input to EU Cyber Resilience Act (CRA) work: it covers one run, not a product, and does not by itself
establish compliance. SBOM duties apply from **2027-12-11** (Regulation (EU) 2024/2847, Art. 71(2)); reporting duties under Art. 14 apply from 2026-09-11 (ADR-0073).

**works today** — implemented in v0.25.1; `--output` default + `nova aibom status` added v0.35.0; `nova aibom generate` (per-deployment automation) added 2026-06-04.

```bash
nova export-aibom ~/.novafabric/capsules/01HX.../            # writes aibom.json in the capsule dir
nova export-aibom ~/.novafabric/capsules/01HX.../ --output /tmp/aibom.cdx.json
nova aibom status                                       # show deadline + per-capsule coverage
nova aibom status --capsules-dir ~/novafabric-data/capsules
nova aibom generate ~/.novafabric/capsules/01HX.../          # generate one (skips if present)
nova aibom generate --all                              # batch: every capsule missing an aibom.json
nova aibom generate --all --force                      # batch: refresh all (overwrite)
# NF-056 CycloneDX 1.7 extensions (opt-in; default output unchanged):
nova aibom generate <cap> --citations --force          # bind components to capsule/evidence digests
nova aibom generate <cap> --tlp TLP:AMBER --force      # distribution marker in metadata.properties
nova aibom generate <cap> --model-card auto --force    # model-card externalReference per model
nova aibom generate <cap> --no-include-datasets --force # suppress type:data components
nova aibom validate <cap>/aibom.json                   # structural + binding check (exit 1 on error)
```

Schema conformance: the BOM follows the official CycloneDX 1.7 JSON schema, with or without
`--citations` (works today). `nova aibom validate` checks required fields and NovaFabric bindings, not the full
upstream schema.

A sealed capsule takes no new file (works today). `nova aibom generate <capsule_dir>` exits `2`
and writes nothing; with `--all` each sealed capsule that would be written is named and counted,
the others are written, and the exit code is `1`. `nova aibom status` counts a sealed capsule
without one as `sealed (AIBOM must be written outside)`, not as missing; it reads only the file
inside a capsule, so it never counts an AI-BOM exported outside one.

Options (`nova export-aibom`):
- `--output, -o PATH` — path to write the AIBOM JSON (default: `<capsule_dir>/aibom.json`;
  a sealed capsule needs a path outside it)

Options (`nova aibom status`):
- `--capsules-dir PATH` — root directory to scan for capsules (default: `$NOVAFABRIC_CAPSULE_DIR` or `$NOVAFABRIC_HOME/capsules`). A path that is not a directory exits `1`, as `nova aibom generate --all` does.

A capsule counts as covered only when its `aibom.json` passes the `nova aibom validate` check.
An empty, corrupt or schema-invalid `aibom.json` is reported as invalid and is not counted.
Before this fix, any file named `aibom.json` counted, so an empty file could show as `complete`.
The dashboard route `GET /api/aibom/status` counts the same way (works today): sealed capsules
without one are in `capsules_sealed_without_aibom`, not in `capsules_missing_aibom`.

Options (`nova aibom generate`) — **per-deployment automation (CRA)**:
- `<capsule_dir>` — optional positional: generate for a single capsule
- `--all` — batch-generate across `--capsules-dir`, skipping capsules that already have an `aibom.json`
- `--capsules-dir PATH` — capsule store for `--all` (default: `$NOVAFABRIC_CAPSULE_DIR` or `$NOVAFABRIC_HOME/capsules`)
- `--force` — regenerate even when an `aibom.json` already exists
- `--citations` — **(NF-056, [ADR-0105](./decisions.md))** bind each model/dataset component to its source capsule/evidence digest (+ ADR-0097 inclusion proof when the manifest records one). Each binding is an `externalReferences` entry of type `evidence`: `url` is `capsule://<run_id>/...`, `hashes` holds the dataset's recorded SHA-256 or else the capsule digest, and `properties` holds `nova:log`, `nova:log_tree_size` and `nova:log_proof`. A recorded digest that is not a SHA-256 is kept in the component property `nova:recorded_model_digest` or `nova:recorded_digest`. Default off (byte-stable output).
- `--tlp TLP:CLEAR|GREEN|AMBER|AMBER+STRICT|RED` — TLP 2.0 distribution marker in `metadata.properties` (`novafabric:tlp`). Default: none.
- `--model-card auto|<path>` — add a `model-card` externalReference to each model component (`auto` derives a `registry://` URI). Default: none.
- `--include-datasets / --no-include-datasets` — emit `type:data` dataset components from lineage (default on).

A damaged line in `model-calls.jsonl` or `tool-calls.jsonl` (not JSON, an integer too long to
parse, nesting deeper than the parser follows) is skipped and the rest of the BOM is built; a
stream that is present but not a readable regular file fails the generation.

Options (`nova aibom validate <bom.json>`) — **NF-056**: structural CycloneDX 1.7 + NovaFabric-binding check (specVersion/bomFormat/serialNumber, TLP marker validity, per-component name/bom-ref/hash-alg, and a digest on every `capsule://` evidence reference). Exit `0` valid, `1` on validation errors, `2` on a missing/malformed file. `--json` emits `{valid, errors}`.

#### nova dataset provenance-card \<asset\> (experimental)

> **Experimental — NF-058, [ADR-0105](./decisions.md).** Emit (and optionally
> sign) a dataset provenance card recording a dataset's source, version, content hash, and **transform
> history**. Feeds the AI-BOM (NF-056) and the SLSA-for-ML attestation (NF-057). Op digests only — never raw
> values, prompts, or cell contents.

```bash
nova dataset provenance-card dataset:gaia@2026-05 \
    --source oci://reg/gaia:2026-05 --version 2026-05 --hash sha256:<64-hex-digest> \
    --license CC-BY-4.0 --tlp TLP:CLEAR --registry-digest sha256:<64-hex-digest> --sign
# pull the transform history from a capsule's lineage derivation edges:
nova dataset provenance-card dataset:x@1 --source oci://x --version 1 --hash <sha256> \
    --from-capsule ./my-capsule --sign --out card.json
```

- `--source`, `--version`, `--hash` (required) — the dataset's source URI, version label, and content SHA-256.
  `--hash` (and `--registry-digest`) must be the **full** digest — 64 hex digits, bare or prefixed
  `sha256:` (case-insensitive; stored lowercase). Anything else — a truncated `b17a`, another algorithm —
  exits 2 and nothing is built or signed. (Before the L32 fix, 2026-10-23, a truncated hash was signed
  into the card.)
- `--from-capsule <dir>` — derive `transformHistory[]` from the capsule's `lineage.jsonl` derivation edges (each `signedOpDigest` is the content hash of the recorded edge). A path that is not a directory exits 2 and nothing is built or signed; before this fix a mistyped path produced (and with `--sign`, signed) a card with an empty `transformHistory`. A capsule directory without `lineage.jsonl` still yields an empty history.
- `--license`, `--tlp`, `--registry-digest`, `--retrieved-at` — optional card fields.
- `--sign [--identity <id>]` — Ed25519-sign the card with the keyring key (reuses the NovaSeal/Evidence-Bundle path). The signature is taken over the canonical-JSON body excluding the signature block. **An unsigned card is schema-invalid** — a signed card is evidence.
- `--out, -o <path>` — write the card JSON (default: stdout).

#### nova export-c2pa \<capsule_dir\>

Export a C2PA v2.3-compatible provenance manifest for AI-generated content (ADR-0074).
Can support EU AI Act Art.50 transparency work (duties from **2026-08-02**). The manifest is an
unsigned JSON record kept beside the output: it is not a signed C2PA Content Credential, does not
mark the output itself, and does not by itself meet Art.50.

**works today** — implemented in v0.33.0.

```bash
nova export-c2pa ~/.novafabric/capsules/01HX.../
nova export-c2pa ~/.novafabric/capsules/01HX.../ --output manifest.json
nova export-c2pa ~/.novafabric/capsules/01HX.../ --training-mining   # adds notAllowed assertion
```

A capsule whose `.seal` does not verify is refused (exit `1`, no manifest; the dashboard API
answers `409`).

Options:
- `--output, -o PATH` — output JSON file (default: `<capsule_dir>/c2pa-manifest.json`;
  a sealed capsule needs a path outside it)
- `--training-mining` — include `c2pa.training-mining: notAllowed` assertion (opt-in)

The output is never written through a link (works today). Inside the capsule (the
default, or any `--output` under the capsule directory) the file is replaced by an atomic
rename after an `O_NOFOLLOW` walk, so a symlink or hard link planted at
`c2pa-manifest.json` is replaced and its target is untouched; a linked directory on the
way (say `outputs -> /elsewhere`) is refused. An explicit `--output` outside the capsule
is written in place, but a symlink, FIFO or device there is refused. A refusal prints one
`x` line and exits 1; nothing is written. A `capsule.yaml` that is not valid YAML is refused
the same way ("not valid YAML", exit 1); unquoted YAML timestamps in it are written as
ISO 8601 text, and `model-calls.jsonl` lines that are not JSON objects are skipped.

A file a capsule's seal covers is never overwritten (works today): on a capsule captured
with `--mark-provenance`, `c2pa-manifest.json` is sealed, so the default output is refused
(exit 2, nothing written). Write the export outside the capsule with `--output`.

Note: the manifest is structurally valid for TSP signing. Hard-binding C2PA verification
requires operator enrollment with a C2PA-certified Trust Service Provider (TSP signing
path deferred to a future release).

#### nova export-compliance \<subcommand\>

Export EU AI Act / ISO / NIST compliance evidence from the ADR-0107 exporters. Each
subcommand reads a capsule or a JSON input and writes a report as JSON (to `--out`, else
stdout). The CLI only parses and serialises — the exporter logic lives in
`novafabric.compliance.export`.

**works today** — implemented in v0.89.0 (`experimental`).

```bash
# NIST GenAI + CSA Agentic profile, built from a capsule's NIST-RMF report (NF-097)
nova export-compliance genai-profile ~/.novafabric/capsules/01HX.../ --evidence tool_permissions,eval_gate --out profile.json

# Control-evidence mapping from a declared catalog — ISO/IEC 42001 or your own (NF-095)
nova export-compliance iso42001 --catalog controls.json --evidence eval_gate --capsule ~/.novafabric/capsules/01HX.../ --out iso.json

# First sealed revision of a GPAI Art. 53 documentation form (NF-093)
nova export-compliance gpai53 --model my-gpai --fields art53.json --out form.json

# Art. 72 post-market-monitoring report; serious findings refer Art. 73 incidents (NF-091)
nova export-compliance pmm --system triage --findings findings.json --occurred-at 2026-07-01 --out pmm.json
```

Subcommands and key options:
- `genai-profile <capsule>` — `--evidence a,b` (governance-evidence kinds present), `--out`. Each CSA Agentic row's `title` is a short NovaFabric description of the evidence checked, not CSA wording; match rows on `area`, which is stable. A focus area is evidenced from the base report only by a positive metric that measures that area, read from a recorded artifact: governance by GV-1.1 (audit coverage), pre-deployment testing by MS-2.5 or MS-2.6 (eval results, a regression report). Content provenance and incident disclosure have no base metric and are evidenced only by `--evidence content_marking` / `incident_record`. Default-derived scores and mere file presence do not count. Releases up to v0.107.0 marked governance, content provenance and incident disclosure evidenced for a capsule holding only `run_id:`; releases up to v0.110.0 marked content provenance and incident disclosure evidenced for a capsule holding one PII redaction record.
- `iso42001 --catalog c.json` — `--evidence a,b`, `--capsule DIR`, `--capsule-id ID`,
  `--standard LABEL`, `--out`. An `evidenced` control carries a reference computed from
  `--capsule`: the capsule's id, a SHA-256 digest over `capsule.yaml` and its model-call, tool-call and
  tool-permission streams, and
  `.seal/manifest.dsse` when its NovaSeal seal verifies. A capsule without `.seal/` is
  exported unsealed (`seal_envelope_path: null`); a capsule whose `.seal` exists but fails
  verification — edited after sealing, a digested stream added after sealing, a damaged or
  substituted seal, or a `.seal` that is a symlink or a file — is refused (exit 2, no report
  written), and so is a capsule whose [seal was removed](architecture/sealing-and-verification.md#a-removed-seal);
  `nova verify DIR` gives the reasons. A seal made before evidence digests
  (ADR-0251) signs the manifest only, so it cannot vouch for the streams and is refused
  the same way. A valid seal means the bytes it names are unchanged since sealing; it does
  not identify the signer, and anyone who can edit a capsule can re-seal it with their own
  key, which verifies unless the verifier is given a pinned CA bundle (`nova verify
  --ca-bundle`; this exporter takes none). Without `--capsule`, evidenced
  controls honestly degrade to `not_evidenced`. `--capsule-id` is optional and must match
  the capsule's own id; given alone it is refused (exit 2). `--evidence` lists the evidence
  kinds you assert are present: they are not read from the capsule, so an evidenced
  control's provenance stays `operator_asserted`. `--standard` labels the report (default
  `ISO/IEC 42001:2023`), so the same command maps any catalog you supply. A repeated
  `control_id` is refused (exit 2).
- `gpai53 --model NAME --fields f.json` — `--out`. `fields.json` is a `{field: value}` object. Each revision's `content_digest` (`digest_scheme: v2`) covers the whole revision — fields, `created_at`, `retention_until`, revision number, predecessor link — and the model name, so a silent edit to any of them fails verification. Revisions sealed before `v2` (no `digest_scheme`) covered `fields` only, and still verify only those; they are accepted only ahead of the first `v2` revision. A form with no revisions does not verify.
- `pmm --system NAME --findings f.json --occurred-at ISO` — `--period-start`, `--period-end`,
  `--out`. A serious finding (severity `critical`/`high`) must carry an
  `incident_classification`, or the command fails closed.

Note: NF-090 (Art. 12): `nova euaiact export` exports the per-run log records, and the
per-capsule Art. 12 conformance report is Python API only (`build_art12_report`, see
[nova euaiact export](#nova-euaiact-export)); NF-092 (Annex IV) by the AIBOM/Annex-IV
exporters; NF-094 (Art. 50 dual-layer receipt) composes with `nova export-c2pa`.

#### nova export-system-card \<capsule_dir\>

Generate and **seal** an auto-generated system/audit card (ADR-0085). The card is
assembled from capsule + eval + lineage facts (`capsule.yaml`, `eval_result.json`,
`lineage.jsonl`) and sealed by reusing the existing DSSE/Ed25519 signing path — no
new crypto. It is **generated, never hand-written**, so it cannot drift from the
capsule it describes. The sealed output is a DSSE envelope (predicate type
`https://novafabric.io/system-card/v0`) that verifies with the same verifier used
for Evidence Bundles.

**works today** — implemented in v0.48.0.

```bash
nova export-system-card ~/.novafabric/capsules/01HX.../
nova export-system-card ~/.novafabric/capsules/01HX.../ -o card.intoto.json --key ed25519.pem
```

Options:
- `--output, -o PATH` — output DSSE JSON (default: `<capsule_dir>/system-card.intoto.json`;
  a sealed capsule needs a path outside it)
- `--key PATH` — PEM-encoded ed25519 private key to seal with. If omitted, a local
  key under `$NOVAFABRIC_HOME/keys/` is created/loaded.
- `--show-key-id` — print the id of the signing key (`--key`, or the local key) and exit. It
  takes no capsule directory and no `--output`, creates no key, and prints no key material.
  Exit `1` if there is no usable key.

The dashboard's system-card export signs with the server's `$NOVAFABRIC_HOME/keys/ed25519.pem`.
An operator runs `nova export-system-card --show-key-id` on that host, with the server's
`NOVAFABRIC_HOME`, and publishes the id separately from the downloads. A recipient passes it to
[`nova verify-envelope --expected-key-id`](#nova-verify-envelope-envelopejson---key-pem).

An absent `eval_result.json` gives `"evaluation": null`. A corrupt one (not JSON, or not a
JSON object), or a `capsule.yaml` that is not a YAML mapping, exits 1 and signs nothing.

Related: eval results now also pin the **asset version** and an optional
**dataset version** (`nova eval`-driven `run_evals`, ADR-0085) so a stored eval
result can be tied back to exactly what was measured.

#### nova export-blob --dest \<uri\>

Export a **batch** of capsules to blob storage with one **signed, verifiable
completeness manifest** ([ADR-0141](./decisions.md),
spec batch-blob-export-v0). Members are
selected explicitly (`--capsule`, repeatable) or by scanning the capsule directory
with an optional `created_at` time range (`--since`/`--until`, inclusive); the
selection is frozen at export start (a batch is a snapshot). Each member is packed
deterministically and written **content-addressed** under `objects/<sha256>` at the
destination — already-present blobs are skipped, so re-runs are **idempotent** and an
interrupted export **resumes**. The Ed25519/DSSE-signed `export-manifest.json`
(validates against `schemas/export-manifest.schema.json`) is written **last** as the
atomic completion marker: it lists every member's `capsule_id`, `content_hash`, and
`size`, plus a `batch_digest` over the sorted member list, so a recipient can verify
integrity **and completeness** offline. Source capsules are never modified.
A capsule holding a symbolic link is refused (exit 2, "Export refused", nothing written):
packing used to follow links and store their targets. See [Concepts](concepts.md#links-inside-a-capsule-are-never-followed-works-today).
A member whose `redaction-proof.json` records `unsafe_skips` refuses the whole batch, as
`nova export-evidence` does — and so does a member with **no usable proof**: none at all
(redaction never ran), one that is not valid JSON (a torn write), or one that is not a JSON
object. `--allow-unsafe-skips` overrides both. Releases up to v0.107.0 read a missing or
truncated proof as "0 unsafe skips" and exported the capsule.
A proof the member's seal does not cover refuses the batch the same way. A member whose `.seal`
fails verification refuses the batch (exit 2) even with `--allow-unsafe-skips`, as
`nova export-evidence` does. The manifest lists, under
`extensions["dev.novafabric.seal_coverage"]`, each member waived that way (`LLM02`,
`skipped (unsafe)`), each member sealed before per-file digests and each member's files the seal
does not cover (`not_covered_by_seal`), and `nova export-blob` prints them. A file the seal does
not cover is not packed in the member; the member itself names it (path and sha256, in archive
headers inside the bytes the signed manifest pins), and `nova verify` prints that. `--strict`
refuses the export (exit `1`, nothing written, the files named) when a member holds any file its
seal does not cover, added after sealing or sealed before per-file digests: a seal that exists
must cover everything. An unsealed member still exports, and `export-blob` has no
`--require-seal`. That list is informational: it is **not covered by the manifest signature**. `nova verify`
does not read it; it derives the same notes from each member's own seal, inside the bytes the
signed manifest pins, so removing or adding an entry changes nothing it reports.
`extensions["dev.novafabric.trust_flags"]` has one entry per member: `seal_check` (`verified`, or
`absent` for a member with no seal, which was not checked against one), `capture_incomplete` and
`capture_tampered`. A flagged capsule still exports, and `nova export-blob` prints its flags.
`nova verify` reads the flags from the member itself, prints them with the number of members that
carry no seal, and under `--strict` exits `1` on a capture flag. A missing seal alone does not
fail `--strict`.
The store that imports a batch keeps one capsule per id, so two **different** capsules with the
same id (for example an edited copy of a capsule directory in the scan root) refuse the batch
(exit 2), and `nova import` refuses a manifest that lists one id with two contents. A capsule
listed twice with identical bytes is imported and counted once.

With `--query`, `--since` or `--until`, a capsule the filter cannot be applied to (no parsable
`created_at`, or with `--query` an unreadable manifest or record) is left out of the batch, and
`export-blob` names it on stderr. The signed manifest does not record it.

`--dest` takes a local directory, `file:///path` or `file://localhost/path` (the absolute
path, percent-decoded), or `s3://bucket[/prefix]`. A `file:` URI naming another host or a
relative path is refused (exit 1). A directory inside a sealed capsule, given as a path or a
`file:` URI, is refused (exit 2, nothing written). The manifest records the decoded path.

**experimental** — implemented; API may change.

```bash
# Local directory (always works, fully offline)
nova export-blob --dest ./exports/audit-q3 -c 01HX... -c 01HY...

# Time-range scan of the capsule store
nova export-blob --dest ./exports/w27 --since 2026-06-29 --until 2026-07-05

# Query filter (ADR-0129 DSL) — composes with the time window
nova export-blob --dest ./exports/gpt4o --query "model = 'gpt-4o'"
nova export-blob --dest ./exports/failures \
  --query "status = 'error'" --since 2026-07-01

# Any S3-compatible endpoint (existing optional boto3 adapter; private endpoints OK)
NOVA_S3_ENDPOINT_URL=https://s3.internal nova export-blob \
  --dest s3://audit-bucket/exports/2026-07/ --worm --worm-retention-days 2555
```

Options:
- `--dest URI` — local directory or `s3://bucket[/prefix]` (any S3-compatible
  endpoint via `NOVA_S3_ENDPOINT_URL`). `azure://` / `gcs://` are **planned**
  (ADR-0141 P2) and report a clear error.
- `--capsule, -c ID|PATH` — explicit member (repeatable); records `query: null`.
- `--capsule-dir PATH` — scan root (default: where `nova capture` writes — `$NOVAFABRIC_CAPSULE_DIR`, else `$NOVAFABRIC_HOME/capsules`).
- `--since / --until RFC3339` — inclusive `created_at` window for the scan;
  recorded as the manifest `query` for reproducibility. An `--until` given as a
  date includes that whole day (UTC); before this fix it stopped at its midnight.
- `--query EXPR` — select members with an [ADR-0129](./decisions.md)
  `where` filter, e.g. `"model = 'gpt-4o'"` or `"status = 'error'"`. **Composes
  with** `--since`/`--until` (both must hold), and is mutually exclusive with
  `--capsule`. The *parsed, canonical* predicates are recorded in the manifest
  `query` field alongside the time window — so a manifest reader sees what was
  asked, not free text they must re-parse. Filters on the query's `where`
  clause only: `run_id` is not a DSL dimension, and grouping by it would invite
  the high-cardinality blow-up the DSL's cardinality cap exists to prevent.
- `--key PATH` — PEM ed25519 signing key (default: the NovaFabric keyring key,
  created if absent).
- `--worm` / `--worm-retention-days N` — write members **and** manifest under WORM
  retention (S3 Object Lock COMPLIANCE via the existing ADR-0031 adapter; local
  dirs get best-effort read-only files); intent recorded in the manifest. An S3 write
  is reported as locked only after the lock is read back: the bucket needs versioning and
  Object Lock, the identity needs
  `s3:GetObjectRetention`, and `s3:DeleteObjectVersion` to remove a version the read shows
  is unlocked (see [server deployment](ops/server-deployment.md)). A member blob
  already at the destination (for example from an earlier export without `--worm`) is
  read back, checked against its hash and locked where it is. If one cannot be locked
  (altered bytes, no permission, a bucket without Object Lock), the command lists it and
  exits 1; the manifest records `worm: null` and names the blob under
  `extensions["dev.novafabric.worm_unlocked"]`. If instead S3 accepts a lock and the
  read back does not confirm it, the export stops with exit 1, this run writes no
  further objects, and it can be run again.
- `--out PATH` — also save a local copy of the manifest.
- `--public-key-out PATH` — save the signer's public key PEM for recipients.

Verify offline (no NovaFabric service; extends `nova verify`):

```bash
nova verify export-manifest.json --public-key export.pub.pem
nova verify manifest.json --public-key pub.pem --dest s3://audit-bucket/exports/2026-07/
```

Verdicts: `VALID` (signature + batch digest + every member's bytes at the
destination check out), `INCOMPLETE` (a member missing, or size/hash mismatch —
e.g. a deleted or tampered blob), `INVALID` (bad signature, count, or batch
digest — e.g. a member quietly dropped from the manifest). Exit 0 only on `VALID`.

#### nova import \<source\>

Import a **batch export** ([`nova export-blob`](#nova-export-blob---dest-uri))
into the local capsule store — the verified inverse of the export
([ADR-0207](./decisions.md), spec
batch-import-v0). `<source>` is either a
directory containing `export-manifest.json` + `objects/`, or a single
`.tar`/`.tar.gz` archive of that layout (the air-gap courier format). An archive is
streamed, never read whole into memory, and bounded with the server-ingest defaults: at
most 10 000 entries, 2 GiB uncompressed, and a 100:1 compression ratio (past 1 MiB) — a
larger one fails to extract (`INVALID`) before its bytes are written. A pax or GNU
long-name header over 1 MiB is refused before it is read; so is a chain of extended
headers too deep to parse. Releases up to
v0.107.0 had no bounds, so a small compression bomb filled the disk or killed the CLI.

**Verification-first, fail-closed:** before any byte enters the store the
manifest must verify (`VALID` — DSSE signature via the supplied public key,
`count`/`batch_digest` consistency, and every member's bytes re-hashed).
`INVALID` or `INCOMPLETE` refuses the **whole** import. Each member's
`capsule_id` becomes a directory name in the store, so it must be one path
segment: an id that is absolute, contains `/`, `\`, `..`, a NUL or other control
character, or names a symbolic link already in the store makes the whole manifest
`INVALID` (exit 3) before any byte is written, in signed and `--allow-unsigned`
mode alike. Before v0.107.0 such an id unpacked a capsule outside the store
(review storage-backup-01). Unpacking is hardened
against hostile archives (absolute paths, `..`, links, devices — refused; a
member that cannot be written, such as a file where an earlier member put a
directory, fails that capsule with exit 6 and a receipt) and
staged: members extract to a scratch directory and are atomically renamed into
place, so a crash never leaves a half-written capsule. Scratch left under
`<store>/.import-staging/` by a killed import is removed by the next one; a
running import holds a lock and is not touched. A leftover with no lock is
removed once it is a day old, and one from another host is kept (works today). A
member whose own seal does not verify is `failed` (`broken seal`, exit 6);
unsealed members import as before, and a seal that verifies says nothing about
who signed it — use `nova verify` with trust anchors for that (works today). A member with no
`capsule.yaml` is not a Run Capsule: it is `failed` (exit 6) and not moved into
the store (works today). A member whose `capsule.yaml` claims a `run_id` another
capsule already holds does not take that run's index row; the receipt says so
under `reindex` (works today). After unpack, lineage
(`lineage.jsonl` → lineage store) and the dashboard `runs_cache` are reindexed
(the offline query index self-scans and needs no rebuild). Every run —
including refusals and dry runs — writes an **import receipt** JSON under
`$NOVAFABRIC_HOME/import-receipts/<import_id>.json` and one hash-chained audit
entry (`capsule.import`).

**Idempotent by content address:** a member whose `run_id` already exists
locally with byte-identical content (same deterministic re-pack hash) is
skipped, so re-running an import is a no-op and an interrupted import resumes.
**Collisions are never overwritten:** same `run_id` with different local
content is reported per-member with both hashes (exit 5); delete the local
capsule with existing retention tooling and re-import to replace it — there is
deliberately no `--force`.

**experimental** — implemented (ADR-0207 P1); API may change.

```bash
# Verified import (the normal path; key from `nova export-blob --public-key-out`)
nova import ./exports/audit-q3 --public-key export.pub.pem

# DR drill: verify + classify with zero writes, same exit codes
nova import ./exports/audit-q3 --public-key export.pub.pem --dry-run

# Air-gap courier archive
nova import batch.tar.gz --public-key export.pub.pem

# Machine-readable report
nova import ./exports/audit-q3 --public-key export.pub.pem --json
```

Options:
- `--public-key PATH` — PEM ed25519 public key of the export signer. Required
  unless `--allow-unsigned`.
- `--allow-unsigned` — skip the DSSE **signature** check only (loud warning;
  recorded permanently as `verification.mode: "unsigned"` in the receipt and
  audit log). All content-hash/size/consistency checks still run — tamper
  still refuses.
- `--capsule-dir PATH` — target store root (default: where `nova capture` writes — `$NOVAFABRIC_CAPSULE_DIR`, else `$NOVAFABRIC_HOME/capsules`).
- `--dry-run` — verify + classify (would-import / would-skip / collision),
  write nothing to the store or indexes; the receipt is still written. Members
  are unpacked into the system temporary directory and checked as in a real
  import, so a member it would refuse is `failed` with the same exit code (works
  today). A failure only the move into the store can hit (permissions, a full
  disk there) is not predicted.
- `--no-reindex` — unpack only; skip lineage + runs-cache updates.
- `--json` — print the import receipt JSON to stdout.

The text report prints capsule ids, problems and failure reasons exactly as they
appear in the export: a `[` in one is shown, never read as terminal styling.

Exit codes: `0` success (imported / already present), `2` usage error, `3`
verification `INVALID` (structure, signature, digest), `4` verification
`INCOMPLETE` (member missing / hash or size mismatch), `5` collision(s), `6`
member(s) failed during unpack. Nothing is imported on 3/4; non-colliding
members still import on 5.

#### nova euaiact export

Export structured EU AI Act Art.12 log events for an authority's request for access to
the logs (Art. 21(2)) (ADR-0076). The Art. 12 duties apply to Annex III high-risk AI
systems from **2 December 2027**, and to high-risk systems that are safety components of
Annex I products from 2 August 2028. Regulation (EU) 2026/1744 (the Digital Omnibus on
AI, Official Journal of 24 July 2026) set those dates in place of 2 August 2026 and
2 August 2027. Check the Official Journal for the dates in force before you rely on them.
The Art. 50 transparency duties are separate and kept 2 August 2026.

**works today** — implemented in v0.33.0.

```bash
nova euaiact export --from 2026-01-01 --to 2026-06-30 --output euaiact-report.json
NOVA_EUAIACT_HIGH_RISK=true nova euaiact export --from 2026-01-01
nova euaiact export --pretty    # Rich table output to terminal
nova euaiact status             # show active configuration
```

Options:
- `--from DATE` — start date or datetime, ISO 8601, inclusive (default: no lower bound)
- `--to DATE` — end date or datetime, ISO 8601, inclusive (default: now). A date without a
  time covers the whole day. A value without an offset is UTC; an offset such as `+02:00` is
  converted. The HTTP endpoint (`POST /api/compliance/euaiact/export`) does not do either yet
- `--capsules-dir PATH` — capsule root (default: `$NOVAFABRIC_CAPSULE_DIR` or `$NOVAFABRIC_HOME/capsules`).
  A path given here that is not a directory is an error (exit 1)
- `--output, -o PATH` — output file (default: stdout as JSON). When the range holds no runs
  it is written as an empty list, replacing an earlier export at that path
- `--pretty` — Rich table output instead of JSON on stdout; with `--output` the JSON file is
  still written

A run whose `.seal` fails verification is still listed (exit `0`, with a warning): its
record starts with `seal_status`, `seal_reason` and `evidence_source: unverifiable`, and
`secret_redaction_proof` and `pii_redaction_manifest` read `unverifiable` (or
`not_covered_by_seal`), never `present` or `absent`.

A record lists `interaction_timestamp` only when `capsule.yaml` has a `created_at` that reads
as a date or datetime. A record that holds none of the event types has an empty list.

A record lists `human_review_event` only when `tool-calls.jsonl` holds a call to a tool named
`human`, or whose name has the word `human` and an oversight word (such as `approval`,
`review`, `input`, `confirm`, `escalate`, `handoff` or `ask`), as in `human_approval`,
`ask_human` or `HumanReview`. It is read from the tool name alone, not from what the call
returned.

Environment:
- `NOVA_EUAIACT_HIGH_RISK=true` — declares this is a high-risk AI system under EU AI Act Annex III
- `NOVA_EUAIACT_PROVIDER=true` — enables provider mode: NovaFabric applies a 120-month
  retention to capsules as policy. That is the Art. 18(1) period for the provider's
  *documentation* (technical documentation, QMS records, declaration of conformity), not
  a log duty. The Act's log floor is 6 months for providers (Art. 19(1)) and deployers
  (Art. 26(6)) alike, unless other Union or national law says otherwise. `nova euaiact
  status` and the HTTP endpoints report the two separately (`log_retention_floor_months`,
  `documentation_retention_months`); `retention_months` keeps its values (6, or 120 in
  provider mode) and now means the retention applied, not the Act's floor.

**Art. 12 conformance report (Python API only, works today).**
`novafabric.compliance.export.euaiact_art12.build_art12_report(capsule_dir,
deployment_id=..., retention_days=None, log_instructions_ref=None,
remote_biometric_identification=False)` maps one capsule's evidence to each row below and
marks it `complete` / `partial` / `missing` with an `evidence_source`. It renders evidence
for an assessment and never certifies conformity. Each row's `requirements[].basis` says
whether it is an AI Act duty (`ai_act`), a standards item that goes beyond the Act
(`standards`) or NovaFabric evidence supporting Act duties (`novafabric_evidence`).

| Row (`field_name`) | Provision | Basis |
|---|---|---|
| `automatic_event_recording` | Art. 12(1): automatic recording of events over the system's lifetime; at most `partial` from one capsule, which shows events recorded in that run, not over the lifetime | ai_act |
| `period_of_use` | Art. 12(3)(a): start and end of each use; required for remote biometric identification (Annex III point 1(a)), reported for every run | ai_act |
| `traceability` | Art. 12(2) chapeau: traceability appropriate to the intended purpose | ai_act |
| `input_output_records` | Recorded model inputs/outputs supporting the Art. 12(2)(a)-(c) purposes; not a separate Act duty | novafabric_evidence |
| `tamper_evidence` | Log integrity protection (prEN 18229-1; ISO/IEC 24970); the Act does not expressly require it | standards |
| `retention` | Art. 19(1) (providers) / Art. 26(6) (deployers): at least six months. A declared `retention_days` below 184, the longest six calendar months, is `partial` and the reason names the shortfall | ai_act |
| `risk_situation_events` | Art. 12(2)(a): risk situations (Art. 79(1)) and substantial modification | ai_act |
| `post_market_monitoring_events` | Art. 12(2)(b): post-market monitoring (Art. 72) | ai_act |
| `deployer_monitoring_events` | Art. 12(2)(c): monitoring of operation (Art. 26(5)) | ai_act |
| `log_instructions_for_use` | Art. 13(3)(f): instructions for use describe log collection, storage and interpretation (operator-declared via `log_instructions_ref`; a blank value declares nothing, and the text is shown on one line, cut at 200 characters) | ai_act |
| `authority_log_access` | Art. 21(2): giving a competent authority access to the logs; a capsule whose seal verifies and binds the evidence streams can be checked offline with `nova verify` | ai_act |
| `rbi_reference_database` | Art. 12(3)(b); only with `remote_biometric_identification=True` | ai_act |
| `rbi_matched_input_data` | Art. 12(3)(c); only with `remote_biometric_identification=True` | ai_act |
| `rbi_verifying_persons` | Art. 12(3)(d), persons per Art. 14(5); only with `remote_biometric_identification=True` | ai_act |

The three Art. 12(2)(a)-(c) rows are at most `partial`: the capsule shows that events were
recorded, but which events are relevant is set by the provider's risk management.
`traceability` and `input_output_records` need the stream itself (`trace.jsonl`,
`model-calls.jsonl`, or the file a `trace_ref` / `model_calls_ref` key names) as a regular
file inside the capsule; the manifest key alone, a link or a directory does not count.
A stream also has to hold a record: capture creates the streams empty for every run, so for
a run that recorded no events the rows read from them are `missing`.

---

## Registry commands (v0.1)

### nova register \<spec.yaml\>

Register an asset from a YAML spec file. Exits 0 on success, 1 on validation or duplicate error.

**A new asset always enters the registry as `development` (works today).** A spec that
declares any other `status:` (`validated`, `pending_approval`, `staging`, `production`,
`archived`) is refused with exit 1 and nothing is written: registration runs no promotion
gate, so it may not place an asset in a gated status. Register, then move the asset with
`nova promote` (maker-checker, or `nova promote direct` with its ADR-0312 gate). The same
rule applies to `POST /api/assets` and `POST /api/assets/register-from-yaml` on
`nova serve` (422 / `ok: false`) and to `POST /v0/assets` on `nova server` (422
`registration_status_not_allowed`).

**A version that was ever in production can never be registered again** (exit 1, like a
duplicate), even after `nova unregister`: other systems pin that version, and new content
under the same number would silently change what the pin means. Register the new content
as a new version. Every registration writes a `register` row to the status history.

### nova suggest-register [\<capsule-ref\>] [OPTIONS]

Analyze captured run capsules and suggest assets to register. Inverts the onboarding workflow —
capture first, then let NovaFabric propose what to register from observed evidence.

**Three modes:**

- **Interactive** (default) — prompts per suggestion: `y` register, `n` skip, `e` open editor, `s` skip.
- `--draft-only` — write draft YAML files to `--output-dir` without registering.
- `--auto` — register all suggestions above `--min-confidence` (default 0.8) without prompting. Prints `N registered, D already registered, F failed` and exits `1` when any registration failed (a draft that does not validate, a registry error), so it can gate a CI step.

**Options:**

| Flag | Description |
|---|---|
| `<capsule-ref>` | Run ID or path. Omit to scan 10 most recent capsules. |
| `--output-dir / -o` | Directory for draft YAML files (default `.novafabric/drafts`). Files are named `<type>-<name>.yaml`; when one name is suggested in several versions (two dated releases of a model), `<type>-<name>-<version>.yaml`. |
| `--draft-only` | Write drafts without registering. |
| `--auto` | Auto-register all suggestions above `--min-confidence`. |
| `--min-confidence` | Confidence threshold for `--auto` mode (default `0.8`). |
| `--skip-types` | Comma-separated asset types to skip (e.g. `prompt,agent`). |
| `--runs-dir` | Base directory containing capsule runs. |

**Confidence scoring:** models = 1.0 (every observed call), tools = 0.8 (min 2 calls), agents = 0.7.

**Post-capture hint:** after every successful `nova capture`, a one-line hint is printed when
unregistered assets are detected. Disable with `NOVAFABRIC_SUGGEST=0`.
The first capsule written to a directory also gets a one-line pointer to GitHub Discussions
(terminal only; disable with `NOVAFABRIC_COMMUNITY_HINT=0`).

**Examples:**

```bash
# Scan 10 most recent capsules interactively
nova suggest-register

# Analyze a specific run
nova suggest-register 01HXAY7M5JZ8R7K4P9DPBYK2WX

# Write draft YAML files for review
nova suggest-register --draft-only --output-dir ./drafts/

# Auto-register high-confidence suggestions, skipping agents
nova suggest-register --auto --min-confidence 0.8 --skip-types agent
```

**Dashboard equivalent:** Registry tab → Suggest Register panel (live suggestions table with one-click Register).

### nova list [--type TYPE] [--status STATUS] [--stale] [--stale-days N]

List registered assets. Optional filters by asset type (`model`, `agent`, `prompt`, etc.) or
lifecycle status (`development`, `staging`, `production`, `archived`).

- `--stale` — only show assets with no promotion, consumption, or eval activity in the last N days.
- `--stale-days N` — inactivity threshold (default: 30). Filters can be combined with `--status`/`--type`.

### nova inspect \<name[@version]\>

Show full metadata for an asset. If version is omitted, shows the latest registered version.

### nova promote

**v0.13.0:** `nova promote` is now a sub-group: `direct`, `propose`, and `approve`
(plus `keygen` since ADR-0312). Old scripts must add `direct` as the first positional
argument.

#### nova promote direct \<name@version\> --to \<status\> [--force] [--significance-gate]

Promote an asset in a single step (no SoD enforcement). Valid transitions:

| Current status | Valid targets |
|---|---|
| `development` | `staging`, `archived` |
| `staging` | `production`, `archived` |
| `production` | `archived` |
| `archived` | `staging` |

Agent assets require a passing eval result to promote to `staging` or `production`: the most
recent result of **every** eval suite must be a pass, and the `promote` policy's
`input.resource.eval_score` is the lowest of those results.
Use `--force` to override the eval gate (interactive confirmation required; audit-logged).
**`production` is a protected stage:** direct promotion into it needs an explicit
`promote_direct` policy allow and is refused by default. See *Protected stages* below.

**`--significance-gate`** (opt-in, ADR-0080) — replace the single-passing-eval
check with a *statistical* regression gate. A Wald SPRT runs over the asset's
recent pass/fail eval sequence, **newest result first** (up to 200 results, or the records of
`--scores-file` from the last to the first), stops at its first verdict, and **only** blocks on a statistically significant
regression (`ACCEPT_H1`). Noise (`ACCEPT_H0`) and inconclusive evidence
(`CONTINUE`, too few runs) do **not** block, so a single-run dip cannot fire the
gate. Default hypotheses are `p0=0.9, p1=0.7, alpha=0.05, beta=0.05` (overridable
via the `promote_asset()` API). The flag is opt-in: omitting it preserves the
default single-passing-eval behavior. `--force` bypasses it.

**`--scores-file <path> [--metric task_pass]`** (NF-007, experimental) — source the
gate's pass/fail sequence from an evidence-grade `scores.jsonl` (the boolean `--metric`)
instead of the `eval_results` table. Omitting `--scores-file` preserves the exact
`eval_results` behavior. The path must exist. With `--significance-gate` (and without
`--force`) it must also be a regular file with at least one record for `--metric`,
otherwise the command exits non-zero and nothing is promoted.

**`--slsa-provenance [--slsa-out <path>] [--identity <id>]`** (NF-031, experimental,
[ADR-0096](./decisions.md)) — on a **successful** promotion,
also emit a DSSE-signed SLSA v1 provenance (`slsa.dev/provenance/v1`) recording the promotion
decision (and the `significance-gate/v1` gate only when that gate ran: an agent asset, promoted to
`staging` or `production`, with `--significance-gate` and without `--force`). The subject
digest is the sha256 of the registered asset spec; the attestation is signed with the keyring
Ed25519 key for `--identity` (default: OS username; this SLSA option is the one place an
identity still defaults) and written to `<name>-<version>.slsa.json`
(or `--slsa-out`). Verify it with `nova verify-envelope`. **Opt-in:** without the flag, promotion
behavior and output are unchanged.

**`--slsa-ml-profile`** (NF-057, experimental, [ADR-0105](./decisions.md)) — with
`--slsa-provenance`, emit the **SLSA-for-ML profile** instead of the generic one: the build type becomes
`https://novafabric.dev/promote-ml/v1`, a `gate-rule` byproduct records the gating rule, and an `eval-verdict`
byproduct carries the sha256 of the asset's recorded eval results (canonical JSON of its `eval_results` rows:
id, suite, pass flag, score, run time — the evidence the promote gate reads), binding the promoted model to the
eval that justified it. A promotion with no recorded eval (e.g. `--force`) gets no `eval-verdict` byproduct and a
warning; releases up to v0.107.0 digested the command's own constants instead, so every promotion of an asset
carried the same "verdict". Use for model assets. Still a valid `slsa.dev/provenance/v1` Statement, DSSE-signed
and `nova verify-envelope`-verifiable.

```bash
nova promote direct my-agent@v1.1 --to staging                       # default gate
nova promote direct my-agent@v1.1 --to staging --significance-gate   # statistical gate (eval_results)
nova promote direct my-agent@v1.1 --to staging --significance-gate \
    --scores-file cand/scores.jsonl --metric task_pass               # gate on evidence-grade scores
nova promote direct my-model@1.0.0 --to staging --slsa-provenance \
    --slsa-out my-model.slsa.json                                    # emit SLSA v1 provenance
nova promote direct my-model@1.0.0 --to staging --slsa-provenance \
    --slsa-ml-profile --slsa-out my-model.slsa.json                  # SLSA-for-ML (NF-057)
```

The dashboard Promote dialog (`Registry tab → PROMOTE →`) maps to `nova promote direct`.

#### Protected stages (ADR-0312) — works today

`nova promote direct` into a **protected stage** is refused unless the `promote_direct`
policy action returns an explicit allow. Today exactly one stage is protected:
`production`. Every other target behaves as before.

- The default policy (`policies/novafabric/defaults/promote_direct.rego`) denies
  `production`. With no OPA binary on `PATH`, NovaFabric runs the allow-all `NoopEngine`
  for the other gates, but **a NoopEngine result does not count as an explicit allow**
  here, so `--to production` is refused.
- `--force` overrides the eval gates only. It does **not** bypass this gate.
- To allow direct promotion for cases you accept, install OPA and point
  `NOVAFABRIC_POLICY_BUNDLE_PATH` at a bundle whose `novafabric.defaults.promote_direct`
  package allows them. The policy input carries `resource.to_status`,
  `resource.asset_type` and `resource.ref`. The CLI subject (`cli-user`) is not an
  authenticated identity, so do not key an allow on it.
- A refusal exits `1` and is recorded as a `policy.deny` audit event with
  `action: promote_direct`.
- The intended route into `production` is `nova promote propose` + `nova promote approve`.

#### nova promote keygen --identity NAME

Create the Ed25519 keyring key that `propose` and `approve` sign with
(`~/.config/novafabric/keyring/<identity>.pem`). Then print the **signer trust-list entry** an
operator adds to bind that key to the identity. Idempotent: an existing key is never
overwritten. This is the only command that creates a key for the maker-checker path,
including the checker of `nova annotate confirm`. A
new key is **not trusted** until it is added to the trust list.

```bash
nova promote keygen --identity alice
# Key for 'alice' created: …/keyring/alice.pem (fingerprint 1a2b3c4d5e6f7a8b)
# To bind it, an operator adds this entry under `signers:` in ~/.novafabric/promote-signers.yaml:
#   - identity: "alice"
#     public_key: <base64 raw Ed25519 public key>
#     fingerprint: 1a2b3c4d5e6f7a8b
#     roles: [proposer, approver]
```

#### Signer trust list (ADR-0312) — works today

`propose` and `approve` verify every signature against an operator-held trust list. It
is found at `NOVAFABRIC_PROMOTE_SIGNERS` if that is set, otherwise at
`$NOVAFABRIC_HOME/promote-signers.yaml`:

```yaml
signers:
  - identity: alice
    public_key: <base64 of the raw 32-byte Ed25519 public key>
    fingerprint: 1a2b3c4d5e6f7a8b   # optional; must match public_key if present
    roles: [proposer]
  - identity: bob
    public_key: <base64>
    roles: [approver]
```

- Each key is bound to **exactly one** identity. A key listed twice refuses the whole file.
- `roles` is drawn from `proposer` and `approver`. Give each person only the roles they hold.
- A missing, unreadable or malformed list refuses maker-checker promotion. It is never
  read as "trust everyone". The file must be UTF-8; any other encoding counts as unreadable.
- The list is a trust anchor: whoever can write it decides who may approve. Keep it
  owned by an operator and read-only to signers. NovaFabric does not sign or protect
  the file itself.

#### nova promote propose \<name@version\> --to \<status\> --identity NAME

Open a maker-checker proposal (maker step). Signs a canonical payload with the keyring key
for `--identity`: proposal id, asset ref, the SHA-256 of the asset's registered spec
(`spec_sha256`), target stage, and a domain-separation tag (`nova-promote-signoff/v2`). Before
the proposal is stored, the signature is verified with the public key the trust list
binds to that identity, and the identity must hold the `proposer` role.

- `--identity NAME` — **required** (no default since ADR-0312). It must name an existing
  key from `nova promote keygen`. A missing key exits `1` and creates nothing.
- Exit `3`: the trust list is missing or malformed, the key is not listed, the key is bound
  to another identity, the role is missing, or the signature does not verify.
- An open proposal stored before ADR-0312 (unverified) is marked `superseded` by the new
  proposal instead of blocking the asset.
- The signature covers the asset's **content**, not only `name@version`: releases up to
  v0.107.0 signed the reference alone, so `unregister` + `register` of different content
  under the same version between propose and approve promoted content nobody reviewed.
  `unregister` now also supersedes the asset's open proposal.

#### nova promote approve \<name@version\> --identity NAME

Approve the open proposal for `name@version` (checker step). The approver signs a payload
bound to that exact proposal: its id, target stage and a hash of the maker's signature.
Before anything changes:

- The stored **maker** signature is re-verified against the trust list **over the asset's
  current content**. An edited proposal, a maker since removed from the list, or an asset
  whose spec changed since it was proposed is refused with exit `3` — as is a proposal signed
  with the v1 scheme (before content binding): re-propose it. A proposal
  stored before ADR-0312 reads as `unverified` and is refused with exit `3`; open a new
  one with `propose`.
- The **checker** signature must verify with the key bound to `--identity`, and that
  identity must hold the `approver` role. Otherwise the command exits `4`.
- Separation of duties compares the **bound** identities and keys, not the typed names.
  If maker and checker resolve to the same bound identity, the command exits `6`.

`--identity NAME` is **required** and must name an existing key. A missing key exits `1`
and creates nothing. On success, promotes the asset and records a `promote.approve` audit
event naming both bound identities and fingerprints. If the promote gates then refuse
(`promote` policy, an agent's eval, the lifecycle), the asset does not move, the proposal
returns to `open` so it can be approved again once the gate clears, and a
`promote.approve_reverted` event records that the approval took no effect.

Rows written before ADR-0312 still read. `nova export-model-independence` reports them
with `signature_verification: unverified`.

`maker_checker_gate.rego` (ADR-0058) is **not evaluated** by any action and has never
blocked anything. Protected-stage gating is the `promote_direct` action described above.

---

## NovaSeal linked-envelope chain maker-checker (v0.14.0, ADR-0059)

Cryptographic two-person authorization at the **capsule signing level**. Two separate DSSE envelopes (Proposal + Approval) are linked via SHA-256 of RFC 8785 JCS-canonicalized bytes. Offline-verifiable without a database.

Distinct from `nova promote propose/approve` (ADR-0058), which enforces two-actor approval for **asset registry lifecycle**. Both can be used together.

### nova policy sign

Sign and version a promotion policy document. The policy defines which certificate subjects are allowed as proposers and approvers. Stored in the NovaSeal Merkle log with a monotonically increasing version number.

```bash
nova policy sign \
  --key admin.pem \
  --cert admin_cert.pem \
  --proposer-subjects "alice,alice-ci" \
  --approver-subjects "bob,carol" \
  --bypass-valid-hours 24
# Policy signed and stored: version 1
```

Options:

- `--key PATH` — path to ECDSA P-256 PEM private key (admin key)
- `--cert PATH` — path to X.509 PEM certificate matching `--key`
- `--proposer-subjects TEXT` — comma-separated list of certificate CN values allowed to propose
- `--approver-subjects TEXT` — comma-separated list of CN values allowed to approve
- `--bypass-valid-hours N` — longest bypass window that counts, in hours (default: 24; range: 1–168). `nova seal verify` ignores a longer bypass
- `--db PATH` — promotion-policy SQLite DB (default: the NovaSeal Merkle log file — `NOVAFABRIC_SEAL_DB_PATH`, then `merkle_db` in `novaseal.yaml`, then `$NOVAFABRIC_HOME/novaseal-merkle.db`; see [NovaSeal Configuration Reference](novaseal-configuration.md#31-path-resolution-order)). This is the store the dashboard SealTab reads. **Default changed:** up to v0.106.0 the code defaulted to `~/.local/share/novafabric/merkle.db` although this reference already named the resolved log; pass that path with `--db` to use a policy signed there.

Prints `Policy signed and stored: version N` on success.

---

### nova seal init

**Experimental** (ADR-0301). Turn on capsule sealing with a **local, self-asserted**
identity, offline, in one command. Sealing stays opt-in: nothing else enables it, and
`nova init` only offers this step.

```bash
nova seal init                     # create the identity + novaseal.yaml
nova seal init --force             # rotate the signing key (same local CA)
nova seal init --force --new-ca    # rotate key and CA (breaks CA-pinned continuity)
nova seal init --home /data/nova   # custom NOVAFABRIC_HOME
```

It writes, under `$NOVAFABRIC_HOME`:

| Path | Content | Mode |
|---|---|---|
| `keys/novaseal/signing.key.pem` | dedicated ECDSA P-256 signing key (not the `nova init` Ed25519 key) | 600 |
| `keys/novaseal/signing.crt.pem` | leaf certificate, issued by the local CA (`CA=FALSE`) | 644 |
| `keys/novaseal/ca.key.pem` | local seal CA key | 600 |
| `keys/novaseal/ca.crt.pem` | local seal CA certificate — pin it with `nova verify --ca-bundle` | 644 |
| `novaseal.yaml` | `profile: local`, first line `# managed-by: nova seal init`, no `tsa_url` | 644 |

Both certificates carry `O=NovaFabric local seal identity (self-asserted)` and no host or
user name. `nova verify` reports capsules sealed with it as
`identity_trust=self-asserted`, or `local-ca-pinned` with `--ca-bundle …/ca.crt.pem`.

| Situation | Result |
|---|---|
| nothing configured | creates the identity (reuses a CA or key left in `keys/novaseal/`); exit 0 |
| configured by `nova seal init` | no change, prints the identity (idempotent); exit 0 |
| configured by an operator (no marker line: KMS, operator CA…) | no change; with `--force`, **refused** (exit 1) — never replaced by a self-asserted identity |
| managed config no longer loads | exit 1, suggests `--force` |
| `--force` | archives key, leaf and config to `keys/novaseal/archive/<UTC>/`, new key + leaf from the **same** CA, `key_rotation` entry in the Merkle log |
| `--force --new-ca` | also archives and replaces the CA; prints that pinned verifiers lose continuity |
| `--force` / `--force --new-ca` with no `novaseal.yaml` | a key (and with `--new-ca` a CA) left in `keys/novaseal/` is archived and replaced, not reused; no `key_rotation` entry, as there is no configured log |
| `--force` with the CA key missing | exit 1; restore it or pass `--new-ca` |
| `--force` with the local CA expired | exit 1, nothing archived; pass `--new-ca`. On first setup an expired CA left in `keys/novaseal/` is archived and replaced |
| `--new-ca` without `--force` | exit 1 |
| an identity to be created or rotated under a home inside a sealed capsule | refused, nothing written; exit 2 |
| `NOVAFABRIC_SEAL_CONFIG` points elsewhere | warns that capture reads that file instead |

The leaf is valid 5 years and the CA 10 years. `--ca-bundle` validates the chain at
verification time, unless the capsule carries an RFC 3161 token that verifies against
`--tsa-ca-bundle` (or `tsa_ca_certs`): the chain is then validated at the token's genTime,
so a capsule stays verifiable after its leaf expires (ADR-0327). Without a trusted
timestamp, rotate before the leaf expires. No network access at any point.

---

### nova seal propose \<capsule-id\>

Create a promotion proposal (maker step). Builds a `promote/proposal/v1` DSSE predicate, validates it against the JSON Schema, signs with ECDSA P-256, and stores at `{data_dir}/promote/{capsule_id}/proposal/{uuid}.json`.

The proposal's `capsule_digest` is the SHA-256 of the capsule's `capsule.yaml` — which binds every evidence file through `evidence_digests` — so the capsule must exist in the capsule store (resolved like every `<capsule-id>` argument); an unknown id exits `1` and nothing is proposed. `nova seal bypass` signs the same digest. Releases up to v0.107.0 signed a hash of the id string, so an approval bound nothing about the capsule's content.

`<capsule-id>` (and `--capsule-id` on `nova seal approve`) may also be the capsule directory path, for example `~/.novafabric/capsules/01KZ…`. The bundles are stored under the capsule's run id — the name of its directory, links resolved — so `nova seal approve`, `nova seal verify` and `nova seal bypass` find them by id or by path. A path that names no capsule is refused ("capsule id must be a run id, not a path"); the bundle store itself refuses any id that is not one name. Proposals, approvals and bypasses created with a path instead of a run id by earlier releases are not found any more: re-propose them.

```bash
nova seal propose capsule-abc123 \
  --justification "All eval gates green; p99 latency < 200ms. Ready for staging." \
  --key proposer.pem \
  --cert proposer_cert.pem
# Proposal created: b7820d90-039c-4d1f-a586-5023c82e9dd4
#   capsule: capsule-abc123
#   proposer: alice
#   policy version: 1
#   Run nova seal approve b7820d90-... --capsule-id capsule-abc123 as a different identity to complete.
```

Options:

- `--justification, -j TEXT` — rationale for the promotion; must be ≥ 20 characters (validated before signing; shorter values cause exit 1 without writing any bundle)
- `--key PATH` — ECDSA P-256 PEM private key (proposer key)
- `--cert PATH` — X.509 PEM certificate matching `--key`
- `--target-env TEXT` — target deployment environment (default: `staging`)
- `--db PATH` — promotion-policy SQLite DB (default: the NovaSeal Merkle log file — `NOVAFABRIC_SEAL_DB_PATH`, then `merkle_db` in `novaseal.yaml`, then `$NOVAFABRIC_HOME/novaseal-merkle.db`; see [NovaSeal Configuration Reference](novaseal-configuration.md#31-path-resolution-order)). This is the store the dashboard SealTab reads. **Default changed:** up to v0.106.0 the code defaulted to `~/.local/share/novafabric/merkle.db` although this reference already named the resolved log; pass that path with `--db` to use a policy signed there.
- `--data-dir PATH` — root directory for bundle storage (default: `$NOVAFABRIC_HOME` when set, else `$XDG_DATA_HOME/novafabric` when set, else `~/.local/share/novafabric`; bundles live under `<data-dir>/promote/<capsule-id>/…`)

Exit codes: `0` (proposal created), `1` (validation error, signing error, or no policy found).

**Prerequisites:** a policy must exist (`nova policy sign` must have been run). The command reads the latest policy and embeds its version number in the predicate.

---

### nova seal approve \<proposal-uuid\>

Counter-sign a proposal (checker step). Fetches the Proposal bundle, displays its contents, prompts for confirmation, then builds and stores an Approval bundle.

```bash
nova seal approve b7820d90-039c-4d1f-a586-5023c82e9dd4 \
  --capsule-id capsule-abc123 \
  --key approver.pem \
  --cert approver_cert.pem
# Proposal details:
#   capsule_id:    capsule-abc123
#   justification: All eval gates green; p99 latency < 200ms. ...
#   proposer:      alice
#   timestamp:     2026-05-15T10:30:00Z
# Approve this proposal? [y/N]: y
# Approval recorded: 8b778f50-ea38-49c2-bcdc-3a69a1f8e841
```

Options:

- `--capsule-id TEXT` — capsule ID (required; must match the proposal's `capsule_id` field)
- `--key PATH` — ECDSA P-256 PEM private key (approver key)
- `--cert PATH` — X.509 PEM certificate matching `--key`
- `--db PATH` — accepted for compatibility and ignored: this command does not read the policy (`nova seal propose` and `nova seal verify` do).
- `--data-dir PATH` — bundle storage root (default: `$NOVAFABRIC_HOME` when set, else `$XDG_DATA_HOME/novafabric` when set, else `~/.local/share/novafabric`; bundles live under `<data-dir>/promote/<capsule-id>/…`)
- `--ca-bundle PATH` — PEM CA bundle the proposer's certificate must chain to before its
  details are shown (default: `$NOVAFABRIC_PROMOTE_CA_BUNDLE`; see *Promote trust root* below)
- `--insecure-self-signed` — accept any self-signed proposer certificate (development only)

If the operator types anything other than `y` at the prompt → exits 0 with "Promotion approval cancelled." No bundle is written.

**`proposal_digest` computation:** `SHA-256(JCS(proposal_envelope_bytes))` — RFC 8785 JSON Canonicalization Scheme, not `json.dumps`. This makes the approval cryptographically bound to the exact bytes the proposer signed.

Exit codes: `0` (approval recorded or cancelled), `1` (proposal not found or damaged, or signing error).

---

### nova seal verify \<capsule-id\> [--offline]

Run the five-check SoD verifier. Loads the Proposal and Approval bundles, loads the policy version recorded in the Proposal, and runs five checks in order (stops at first failure).

When a capsule has more than one stored proposal (for example after a re-proposal), the checks
run on one of them: of those whose signature verifies, the one with the latest signed
`timestamp`. A re-proposal therefore needs its own approval; until it has one, the capsule
fails with exit `8`, even if an earlier proposal was approved.

```bash
nova seal verify capsule-abc123 --ca-bundle /etc/novaseal/promote-ca.pem
# SoD verification passed   (exit 0)

nova seal verify capsule-abc123 --insecure-self-signed   # development only
# SoD verification passed   (exit 0; signer identity NOT checked)
```

**Promote trust root (ADR-0315, experimental).** Every proposal, approval, signed policy and
bypass carries the certificate that signed it, so the name the policy matches on is only as
trustworthy as the CA that issued that certificate. The verifier therefore requires a trust
root: `--ca-bundle` (or `$NOVAFABRIC_PROMOTE_CA_BUNDLE`), and every signer must chain to it
(offline RFC 5280 path validation, the same code NovaSeal uses for `nova verify --ca-bundle`).
With neither set, verification refuses with exit 3 and says how to configure one;
`--insecure-self-signed` (or `NOVAFABRIC_PROMOTE_INSECURE_SELF_SIGNED=1`) accepts any
self-signed signer and is meant for local development only. `nova serve`, `nova server` and
`nova export-model-independence` read the same environment variables.

**The five checks and their exit codes on failure:**

| Check | Description | Exit code |
|---|---|---|
| 1 | Proposer cert subject ∈ `policy.proposer_key_ids` | 3 |
| 2 | Approver cert subject ∈ `policy.approver_key_ids` | 4 |
| 3 | `proposal_digest` in Approval = SHA-256(JCS(Proposal envelope bytes)) | 5 |
| 4 | `approver_subject ≠ proposer_subject` (no self-approval) | 6 |
| 5 | Approval timestamp > Proposal timestamp (ordering) | 7 |

Additional exit codes:
- `3` — also: no trust root configured, a signer that does not chain to it, or a signed
  policy whose signature does not verify
- `2` — the `--ca-bundle` file cannot be read
- `8` — no approval: the Approval bundle is missing, or the approver signed `decision: rejected` (releases up to v0.107.0 ignored the signed decision, so a rejection passed)
- `9` — Proposal bundle not found for capsule
- `10` — the capsule does not exist (including a path that names no capsule), or is not the one that was proposed: the proposal's (or a
  bypass's) signed `capsule_digest` is not the SHA-256 of its `capsule.yaml` now — the capsule
  changed after approval, or the proposal predates content binding (it signed a hash of the id;
  the message says to re-propose). A bypass signed for other content is ignored.
- `11` — the proposal or approval bundle file is damaged: it cannot be read, is not a JSON
  object, or holds no `envelope` string (the message names the bundle). Releases before this fix
  ended in a traceback. A damaged bypass file is ignored. With more than one stored proposal, one
  damaged proposal file is enough: it may be the newest, so no older approval is used. Remove or
  restore the named file.
- `1` — other error (missing policy, malformed envelope)

`POST /api/seal/{capsule_id}/verify` (`nova serve`) and `POST /v0/seal/{capsule_id}/verify`
(`nova server`) run the same check against the capsule the server holds and return
`content_checked: true` on a pass; a capsule id that is not one safe path segment is `400` on
`/v0`. Before this fix the `/v0` route never passed the capsule, so it answered `passed: true`
for content changed since approval and for a capsule the server does not hold. A caller of the
library `verify_sod()` without a `capsule_dir` gets `content_checked: false`: nothing bound the
approval to the content.

When a bypass is active, `/v0` answers `passed: true` with a `message` that starts
`bypass active until` and an empty `check_results`: the five checks did not run.

Options:

- `--offline` — skip any network calls (accepted; fully functional in v0.1 since no Rekor calls are made at verify time)
- `--db PATH` — promotion-policy SQLite DB (default: the NovaSeal Merkle log file — `NOVAFABRIC_SEAL_DB_PATH`, then `merkle_db` in `novaseal.yaml`, then `$NOVAFABRIC_HOME/novaseal-merkle.db`; see [NovaSeal Configuration Reference](novaseal-configuration.md#31-path-resolution-order)). This is the store the dashboard SealTab reads. **Default changed:** up to v0.106.0 the code defaulted to `~/.local/share/novafabric/merkle.db` although this reference already named the resolved log; pass that path with `--db` to use a policy signed there.
- `--data-dir PATH` — bundle storage root (default: `$NOVAFABRIC_HOME` when set, else `$XDG_DATA_HOME/novafabric` when set, else `~/.local/share/novafabric`; bundles live under `<data-dir>/promote/<capsule-id>/…`)
- `--ca-bundle PATH` — PEM CA bundle every promote signer must chain to (default:
  `$NOVAFABRIC_PROMOTE_CA_BUNDLE`)
- `--insecure-self-signed` — accept any self-signed signer (development only)

**When a bypass counts.** An active bypass skips the five checks only if all of these hold:
its signature verifies and its signer chains to the trust root; the signer's certificate
subject is in the **latest** policy's `approver_key_ids`; the signed predicate names this
capsule; it is unexpired by its **signed** `valid_until`; its **signed** `issued_at` is not in
the future (5 minutes of clock difference are allowed); its window, `issued_at` to
`valid_until`, is no longer than the **latest** policy's `bypass_valid_duration_hours`; and
the audit log holds its
`seal.bypass.create` entry (same capsule, `bypass_uuid` and envelope SHA-256) and no
`seal.bypass.abort` for it (review r8: a bypass file planted in the store without `nova seal
bypass` has no entry and no notification). The copy of `valid_until` in the
bundle store is not signed, so it can shorten a bypass but never extend it. A bypass that
fails any condition is ignored and the five checks run as usual.
`NOVAFABRIC_PROMOTE_BYPASS_AUDIT_OPTIONAL=1` skips the audit-entry check, for a bundle store
copied without its audit log; the message then says `audit entry not checked`.

**Bypasses signed before `issued_at` existed (releases before 0.111.0).** 0.111 still honours
them, and the message says so; **from 0.112.0 they are refused**, so create a new one before
upgrading. Until then their window is counted from the `seal.bypass.create` entry, or from now
when the audit check is skipped, and must also fit the policy.

**Policy-time loading:** the verifier loads the policy version recorded in the Proposal's `policy_version` field, so a policy change after proposal creation does not *grant* anyone retroactively (ADR-0059 §Proposal-time policy). It also loads the latest policy, and a proposer or approver the latest policy no longer lists is **revoked**: SoD fails (exit `3` for the proposer, `4` for the approver) however old the policy the proposal cites. A newer policy that still lists both signers leaves an in-flight proposal valid.

**Promotion dossier (experimental, Python only — there is no `nova` command).**
`novafabric.promote.dossier.build_dossier(candidate_dir, baseline_dir, policy_store=…,
bundle_store=…)` gathers, for a person to read, the seal verification of both capsules, the
`nova diff` counts and the approver these five checks accepted. Nothing is compared when a capsule
is missing or fails verification (`diff.status` is `not_compared`). Everything absent or unverified
is listed in `gaps`; `not_assessed` names what it does not look at (evaluation results, lineage,
risk policy). It gives no pass/fail verdict, approves nothing and writes nothing.

---

### nova seal bypass

Create a time-limited, signed bypass of the maker-checker separation-of-duties requirement
for one capsule. Use sparingly — every bypass leaves a permanent audit trail.

```bash
nova seal bypass <capsule-id> --reason "<justification, at least 50 characters>" \
  --key signer.pem --cert signer_cert.pem [--duration 24h]
```

Options:
- `<capsule-id>` (required) — capsule to bypass SoD for
- `--reason TEXT` / `-r` (required) — human-readable justification, at least 50 characters
- `--key PATH`, `--cert PATH` (required) — ECDSA P-256 private key PEM and X.509 certificate PEM that sign the bypass
- `--duration TEXT` — validity window, e.g. `24h`, `7d` (default: `24h`, maximum `168h`). A window longer than the latest policy's `--bypass-valid-hours` is refused: nothing is stored and the command exits 1. When no policy can be read, the bypass is stored with a warning and `nova seal verify` decides
- `--target-env TEXT` — target environment (default: `production`)
- `--notify EMAIL` — address to notify (repeatable). Signed into the bypass as `mailto:<addr>` and passed to the configured channel in the event's `recipients`; NovaFabric itself sends no email, and a warning says so when no channel is configured
- `--data-dir PATH` — promote-bundle data directory (default: `$NOVAFABRIC_HOME` when set, else `$XDG_DATA_HOME/novafabric` when set, else `~/.local/share/novafabric`; bundles live under `<data-dir>/promote/<capsule-id>/…`)
- `--db PATH` — promotion-policy SQLite DB, read only for the `--duration` limit above (default: as for `nova seal verify`)

The bypass is recorded in the NovaSeal bypass log. The dashboard **SealTab** shows all active and expired bypasses with approver identity.

**Fail closed (works today).** The bypass is stored only after its `seal.bypass.create` entry is in the hash-chained audit log (actor `cli-user`, the certificate's name as `authorized_by`, the envelope's SHA-256, the configured notification channels). If that entry cannot be written, the bypass is refused, nothing is stored or announced, and the command exits 1. If the entry was written but the bypass file cannot then be stored, a `seal.bypass.abort` entry withdraws it and the command exits 1 (review r8).

**Notifications.** The signed predicate records the channels configured at signing time: `notification_status` is `pending` when `NOVA_BYPASS_NOTIFY_FILE` or `NOVA_BYPASS_NOTIFY_WEBHOOK` is set, `not_configured` otherwise, never `sent`. Delivery happens after signing and its outcome is the `seal.bypass.notify` audit entry. The webhook has a 5 s total deadline. See [NovaSeal configuration §4.1](novaseal-configuration.md#41-maker-checker-bypass-notifications).

Exit codes: `0` bypass stored; `1` invalid input, a window over the policy limit, signing error, or the audit entry could not be written (nothing stored).

---

### nova seal migrate-bundles

Copy proposals, approvals and bypasses that earlier releases left in older locations into the
directory `nova seal` writes.

```bash
nova seal migrate-bundles            # list what would be copied
nova seal migrate-bundles --apply    # copy it
```

With `NOVAFABRIC_HOME` unset, bundles are written to `$XDG_DATA_HOME/novafabric` (or
`~/.local/share/novafabric`) and also **read**, never written, from two older places:
`~/.novafabric` (where the server and the dashboard kept them) and `~/.local/share/novafabric`
(where the command line kept them whatever `XDG_DATA_HOME` said). `nova seal`, the server, the
dashboard and `nova export-model-independence` all read them, unless `--data-dir` names a directory.
`nova doctor` names the capsules whose bundles are only there.

- `--apply` — copy the files. Without it nothing is written.

Files are copied: none is moved, deleted or overwritten. A different file already at the
destination is reported as a conflict (the destination's copy is the one in use), and symbolic
links are reported and not followed. With `NOVAFABRIC_HOME` set there is nothing to copy.

Deleting a bundle from the new directory does not revoke it: the older copy still counts, and
no command removes an approval. A bypass is withdrawn only by a `seal.bypass.abort` audit entry.

Exit codes: `0` nothing is left for you to do; `1` a file could not be copied (conflict, symbolic
link, read or write error, or a destination inside a sealed capsule).

---

### nova seal log verify

Verify the integrity of the NovaSeal Merkle log — checks that the log has not been tampered with since the last append.  Supports both SQLite (default) and Postgres backends (Scale-S4).

```bash
nova seal log verify [--db URI] [--full] [--verbose]
```

Options:
- `--db URI` — Merkle log path (SQLite file) **or** `postgresql://` DSN for Postgres backend.  Default: `$NOVAFABRIC_SEAL_DB_PATH` or `~/.novafabric/novaseal-merkle.db`.  Postgres requires `pip install novafabric[seal-postgres]`.
- `--full` — also re-hash every stored entry against its leaf hash (Postgres; the SQLite backend always does this).  Default on Postgres: the entry re-hash is spot-checked on up to 1 000 random leaves.
- `--verbose` / `-v` — show per-leaf details on failure.
- `--consistency N` — additionally emit + verify a consistency proof from tree size `N` to the current head (experimental, ADR-0041 v0.2). Without `--old-root` the old root is the log's own stored head at `N`, which a log rewritten together with its stored heads also rewrites, so the output says `Consistency proof … internal consistency only`.
- `--old-root HEX` — with `--consistency N`: the root at size `N` as you published, witnessed or anchored it earlier. Only then is the result an **append-only proof** (`Append-only proof N → M: OK`); a rewritten log fails it (exit `2`). The proof follows the log's root version (ADR-0313; printed as `Root version:`): an RFC 9162 consistency path for a v2 log (every log created from ADR-0313 on), an aligned perfect-subtree decomposition for a v1 log (created earlier). Either is verified against both tree sizes, not only both roots.

Returns exit code 0 if the log is consistent, 1 if tampered or inconsistent, 2 if a `--consistency` proof fails (or `--old-root` is given without `--consistency`), 3 if no log exists at the location. The log is opened read-only and is never created: releases up to v0.107.0 created an empty log at a mistyped `--db` and printed `Consistency: OK`.

**What a clean result guarantees, and what it costs.** Every run — with or without `--full`, on either backend — recomputes the Merkle root from **every** stored leaf hash and compares it with the recorded tree head, so tampering with any leaf hash is detected. It also fails when a stored tree head covers more leaves than the log holds, which is what removing the newest leaves leaves behind; an attacker who removes those heads too is caught only by `--old-root`. Nothing is trusted that is not re-derived from the stored data. The price is linear cost: the root pass is O(N). *Measured:* ~1.9 s end to end at 1 M entries (GitHub-hosted runner + Postgres 16, 2026-09); the hashing alone, in-process with no database, measured 1361 ms at 1 M (2026-09) and scales at roughly 1.2 µs per leaf (re-measured on a laptop, 2026-10). At millions of entries, schedule verification as an audit job rather than running it interactively. An earlier `p99 < 200 ms at 1M entries` target (Scale-S4) was never met and has been **withdrawn by decision** ([ADR-0268](decisions.md)): reaching it would mean checking only sampled leaves against a signed tree head, a weaker guarantee.

**Examples:**

```bash
# SQLite (default)
nova seal log verify

# Postgres — samples the entry re-hash; the root is still recomputed from every leaf
nova seal log verify --db postgresql://user:pass@db.example.com/nova

# Full audit (slower — re-hashes every entry_json)
nova seal log verify --db postgresql://... --full

# Append-only since a tree head you published at size 1000
nova seal log verify --consistency 1000 --old-root 3f9c…
```

**Env var:** `NOVAFABRIC_SEAL_DB_PATH` — sets the default `--db` value; accepts both file paths and `postgresql://` DSNs.

---

### nova seal ratchet (experimental, v0.50.0, ADR-0089)

Forward-secure per-node signing key ratchet. Opt-in — the static-key NovaSeal
signing path remains the default. State lives under
`$NOVAFABRIC_HOME/seal/ratchet` (override: `NOVAFABRIC_RATCHET_DIR`).

```bash
nova seal ratchet init --node-id node-a      # provision epoch-0 chain key
nova seal ratchet rotate --node-id node-a    # advance epoch; erase old chain key (best-effort)
nova seal ratchet status --node-id node-a    # current epoch + registry history
```

Properties:
- `K_{i+1} = HKDF-SHA256(K_i)`; per-epoch Ed25519 key derived deterministically from `K_i`.
- Compromise at epoch N cannot forge epochs < N (old chain keys erased); current/future epochs remain forgeable until detected — rotate often.
- Epoch public keys are appended to an append-only registry; verification rejects seals claiming an epoch older than the registry's latest (rollback detection).
- Secure erase is best-effort (overwrite + delete); journaling filesystems and SSD wear-levelling may retain stale blocks — see ADR-0089.
- `--node-id` must be one file name (no `/`, `\`, `..`, NUL or control characters); anything else is refused (exit 1).
- `init` refuses a node whose state file is missing but whose keys are already in the registry: a second epoch-0 key would give one epoch two keys. Restore the state from backup or use a new node id.
- A damaged state file or registry line, or a registry naming two keys for one epoch, is an error naming the file (and line); a signature is never verified against an ambiguous or unreadable registry.

---

### nova eval agent

Run the legacy asset-based evaluation suites declared in an agent's spec (`spec.evals`,
resolved via the `novafabric.evals` entry-point group) and store the results in the
registry. Prefer `nova eval run` for new work.

```bash
nova eval agent <name@version>
```

Options:
- `<name@version>` (required) — asset reference (e.g. `my-agent@0.3.0`)

Results are stored in `eval_results` table and checked against the Rego gate for promotion eligibility.

Exit codes: `0` when every suite passes; `1` on FAIL — including a suite named in `spec.evals`
that is not installed — or when the asset is not found. Before this release a FAIL printed `FAIL`
but exited `0`, so the command could not gate a CI step; it now matches `nova eval run`.

### nova eval run

Run a standard evaluation suite against a capsule directory.

```bash
nova eval run <capsule-dir> --suite SUITE_ID [--config KEY=VALUE] [--output result.json]
```

Options:
- `<capsule-dir>` (required) — run capsule directory
- `--suite SUITE_ID` / `-s` (required) — a suite ID from `nova eval list` (e.g. `novafabric-smoke-v1`, `gaia-v1`)
- `--config KEY=VALUE` / `-c` — config pairs passed to the suite adapter
- `--output PATH` / `-o` — write the EvalResult JSON to this file (the input `nova eval compare` reads)

For a container suite the result's `oci_digest` is the digest the run was pinned to
(`NOVAFABRIC_<SUITE>_OCI_DIGEST`): an empty value from the container is filled in with it,
and a container that reports a different digest is refused (exit 1), since its result would
name an image that did not run.
A container result whose `suite_id` differs from the suite that was run (for example a
mis-tagged image built for another benchmark) is refused too (exit 1), rather than stored
as that suite's score.

Exit codes: `0` on PASS, `1` on FAIL or when the suite cannot run. A result that claims
`passed: true` while one of its metrics has `passed: false` or a non-finite value (NaN) is
a FAIL: the command names those metrics and exits `1`. So is a metric whose `passed` flag
disagrees with `value >= threshold`, reported as an inconsistent metric, and one whose
required `threshold` is not a finite number, reported as an unverifiable metric. The
`--output` file keeps the
suite's own record unchanged, except for a broken seal (below). An `--output` path that cannot be written (missing directory,
a directory, no permission) is named on stderr and exits `1`, whatever the verdict.

**Sealed capsules (works today).** When the capsule has a seal that does not verify (for
example a sealed file was edited after sealing), the run is a FAIL whatever the metrics say:
the command names the reason, exits `1`, and the `--output` file has `passed: false` with the
same message in `notes`. An unsealed capsule is evaluated as before. The check is the one
`nova verify` applies with your `novaseal.yaml` profile, so a pinned signer CA applies; without
one it does not establish who signed. It does not fail a capsule for files the seal does not
name (`nova verify --strict` does).
`POST /api/eval/run` applies the same rule and lists the reason in `findings`.

### nova eval evidence-gate (experimental)

A **report-only** verdict on whether a candidate
[experiment](#nova-experiment-run--list--show--compare-experimental-adr-0120) may be considered,
given the evidence under its scores. It blocks and writes nothing, and **exits `0` for every
verdict** (`2` only for a command line it cannot parse), so a CI step that runs it never fails on
the result.

```bash
nova eval evidence-gate <baseline_id> <candidate_id> \
    --metric exact_match --direction higher-better [--json]
```

| Verdict | When |
|---|---|
| `FAIL` | A capsule was altered (for example `evidence_modified`, `signature_invalid`, `seal_removed`), or the ADR-0080 gate finds a significant regression |
| `UNKNOWN` | Anything is missing or cannot be checked: an experiment or capsule, a seal, a finished capture, a scored item, the same items on both sides, a comparable score config, or enough items to decide |
| `PASS_CANDIDATE` | None of the above, the gate answers `accept_h0`, and the observed pass rate is at least `--p0` |

`PASS_CANDIDATE` is not an approval: a person decides whether to promote.

Options: `--metric` and `--direction higher-better|lower-better` (both required), `--p0`, `--p1`,
`--alpha`, `--beta` (as for `experiment compare`), `--experiments-dir`,
`--accept-unsigned-scores`, `--json`.

**Unsigned scores.** A score added after a capsule was sealed, which includes what
`nova experiment run` writes for a sealed capsule, is in the [score store](#score-store-experimental),
which no seal covers. It gives `UNKNOWN` unless you pass `--accept-unsigned-scores`.

**Not covered:** only boolean, higher-is-better metrics are judged (anything else is `UNKNOWN`);
experiment records are not signed; a seal is checked as `nova verify` checks it, so without a
pinned CA it does not say who signed; judge calibration and the score's subject are not checked;
no MLflow call is made.

### nova eval cost \<document\>

Render a self-reported eval-cost / compute disclosure (ADR-0154 D2, NF-229,
**experimental**).

```bash
nova eval cost cost.json
nova eval cost cost.json --json
```

Options:
- `<document>` (required) — JSON file with `wall_seconds`, `token_in`, `token_out`,
  `usd_cost`, and optionally `energy_wh` / `hardware_ref`
- `--json` — emit the record as JSON instead of text

Exit codes: `0` rendered; `2` when the document is missing or malformed, or a figure is
negative or not a finite number (`NaN`, `Infinity`).

**Scope, honestly:** every figure is **self-reported by the harness**. NovaFabric
discloses what it was given — it does not measure, verify, or certify these values,
and it does not run the eval. Both output modes carry that honesty line, `--json`
included, as an `honesty_line` field.

This slice reads the figures from the document you pass. Reading `facets.eval_cost`
from a sealed capsule (`--capsule <run_id>`) is **planned**, not implemented.

### nova eval inter-rater

Report how far the human raters of each score criterion agree (ADR-0154 D4, NF-224,
**experimental**).

```bash
nova eval inter-rater --capsule runs/01HX.../
nova eval inter-rater --capsule runs/01HX.../ --name helpfulness --json
```

Options:
- `--capsule PATH` (required) — run capsule directory; its `scores.jsonl` is read
- `--name NAME` — report only this score criterion (`Score.name`)
- `--json` — emit the report as JSON instead of text

It keeps the `source: human` records of `scores.jsonl` (judge, code and heuristic scores
are counted and ignored), drops records a correction superseded (ADR-0119), and computes
**Krippendorff's alpha** per criterion: nominal distance for boolean and categorical
scores, interval distance for numeric ones. Alpha takes any number of raters and items
that not every rater scored. Each criterion gets a reliability tier from the ADR-0154
bands: alpha >= 0.80 `reliable`, 0.67 to under 0.80 `tentative`, below 0.67 `unreliable`.

- **No value when agreement cannot be measured.** A criterion where no item has two or
  more raters, where every rating is identical, or whose scores mix value types is
  reported with `value: null`, no tier and a `reason` — never as perfect agreement.
- **Raters are digests.** `rater_refs` lists the `sha256:` of each `evaluator_id`; the
  report never prints the id. The digest is unkeyed, so it hides the id from a reader of
  the report, not from someone who can guess it.
- When one rater scored the same item twice without a correction, the later record counts
  and the repeat is counted in `duplicate_ratings_ignored`.
- Both output modes carry the evaluation-integrity honesty line (`honesty_line` in JSON).

Exit codes: `0` report produced (including a capsule with no human scores); `2` the
capsule directory is missing, `scores.jsonl` cannot be read (or is a link), or `--name`
matches no human-scored criterion.

**Scope, honestly:** report only — nothing is written to the capsule. `--capsule` takes
a directory, not a run id. Cohen's and Fleiss' kappa and the `facets.inter_rater` capsule
facet described in ADR-0154 are **future design**.

### nova eval dataset-version verify

Verify a dataset-version chain and flag a split swap (ADR-0154 D4, NF-226,
**experimental**).

```bash
nova eval dataset-version verify chain.json --public-key signer.pub
nova eval dataset-version verify chain.json --ref v3 --public-key signer.pub --json
```

Arguments and options:
- `CHAIN` (required) — a JSON array of entries in append order, each
  `{version, dataset_hash, split_hash, supersedes, effective_at, sig}`; hashes are
  `sha256:<64 lowercase hex>`, `effective_at` is ISO 8601 with a UTC offset, `sig` is
  optional (`{alg: "ed25519", key_id, value}`, base64url)
- `--ref VERSION` — the version a score cites; it must match exactly one entry
- `--public-key PATH` — Ed25519 public key (PEM) the entries are signed with
- `--json` — emit the report as JSON instead of text

Findings, each named in the report:
- `split_swap` — the same `version` published again with a different `split_hash`, so
  two runs that both cite it scored different splits; `dataset_swap` for a different
  `dataset_hash` with the same split; `duplicate_version` for an exact repeat
- `multiple_roots`, `broken_link`, `fork` — the `supersedes` links must form one line:
  one first entry with `supersedes: null`, every later entry superseding an earlier
  version, no version superseded twice
- `effective_at_out_of_order` — `effective_at` goes backwards in append order
- `unsigned_entry`, `bad_signature` — with `--public-key`, each entry's signature over
  its canonical bytes (sorted-key compact JSON without `sig`) must verify
- `ref_unresolved`, `ref_ambiguous` — `--ref` matches no entry, or more than one
- `empty_chain`

Exit codes: `0` verified (signatures checked, no finding); `3` no finding but signatures
not checked (no `--public-key`), so the chain is `unverified`; `4` at least one finding;
`2` the document or key cannot be read, is larger than its cap, is malformed (invalid
JSON, duplicate keys, unknown fields), or the key is not Ed25519 (a key type or curve the
crypto library cannot load included). Both output modes carry
the evaluation-integrity honesty line (`honesty_line` in JSON).

**Scope, honestly:** read-only over a chain document you supply. NovaFabric does not hash
the dataset or its splits, so it checks the chain's consistency and signatures, not that
the hashes match the data. Reading the chain from a capsule (`--capsule <run_id>`) and the
`facets.dataset_version_integrity` capsule facet described in ADR-0154 are **future
design**.

### nova eval compare

Compare two EvalResult JSON files (as written by `nova eval run --output`) and report regressions.

```bash
nova eval compare baseline.json candidate.json [--alpha 0.05] [--min-samples 5]
```

Options:
- `<baseline>` `<candidate>` (required) — the two EvalResult JSON files
- `--alpha FLOAT` — significance level / relative-delta threshold (default: `0.05`); must be
  greater than 0 and less than 1, otherwise exit 2
- `--min-samples N` — minimum `sample_size` that enables the z-test (default: `5`, at least 1).
  A file whose `sample_size` is below `1` is invalid, as the schema says, and is refused like
  any malformed file (exit `1`)

A **regression** is a significant *decrease* of a metric: eval metrics are higher-is-better
(the schema's `threshold` is the minimum acceptable value). With both files carrying a
`statistical_context` of at least `--min-samples` samples and a confidence interval, a
one-sided z-test decides; otherwise a relative decrease above `--alpha` is a regression. The
relative rule also applies when both intervals have zero width (every sample passed or
every sample failed), since they give no variance to test against.
An improvement is never one.

Exit codes: `0` every baseline metric held or improved; `1` a regression; `2` the files
cannot be compared — different `suite_id`s, a baseline metric is missing from the
candidate (a suite that crashed before writing it, or a renamed metric), or a compared
value, or a confidence bound used by the z-test, is `NaN` or infinite. This includes
one-sided intervals written with an infinite bound. So
`nova eval compare baseline.json candidate.json && echo "No regression"` works as a CI
gate: a run that lost its metric fails it. A metric only the candidate has is ignored.

### nova eval list

List all registered eval suite adapters discovered via the `novafabric.eval_suites` entry-point group.

```bash
nova eval list
```

Output columns: **Suite ID**, **Version**, **OCI Digest** (`host-env` for suites that run locally), **Entry Point** (importable module path).

Built-in suites:

| Suite ID | Version | Notes |
|---|---|---|
| `novafabric-smoke-v1` | 0.1.0 | Fast structural check, no OCI container: `capsule.yaml` (at most 16 MiB) parses and its `run_id` is a non-empty string (`run_id: null` fails), and the replay policy it names (`replay_policy_ref`, default `replay.yaml`) is a regular file in the capsule root (a ref with a path separator or a NUL fails the check) |
| `gaia-v1` | 0.1.0 | GAIA Lvl-1/2/3 benchmark (OCI-pinned) |
| `mmlu-v1` | 0.1.0 | MMLU 57-subject knowledge benchmark (OCI-pinned) |
| `truthful-qa-v1` | 0.1.0 | TruthfulQA adversarial honesty benchmark (OCI-pinned) |
| `swe-bench-verified-v1` | 0.1.0 | SWE-bench Verified coding benchmark (OCI-pinned) |
| `agentbench-v1` | 0.1.0 | AgentBench multi-task agent benchmark (OCI-pinned) |

**Container suite contract.** NovaFabric publishes no eval image (ADR-0308); an image you
build for an OCI-pinned suite is run as `docker run --rm -v <capsule>:/novafabric/eval-capsule:ro
<image>@<digest> <argv>`, where the capsule is the read-only mount and `<argv>` is fixed per suite:

| Suite | Argv inside the container |
|---|---|
| `gaia-v1` | `gaia-run --capsule /novafabric/eval-capsule --output stdout` |
| `mmlu-v1` | `mmlu-run --capsule /novafabric/eval-capsule --output stdout` |
| `truthful-qa-v1` | `truthful-qa-run --capsule /novafabric/eval-capsule --output stdout` |
| `swe-bench-verified-v1` | `swe-bench-run --capsule /novafabric/eval-capsule` |
| `agentbench-v1` | `agentbench-run --capsule /novafabric/eval-capsule` |

The binary writes one EvalResult JSON document to stdout and exits `0`; a non-zero exit or
unparseable stdout fails the run.

Third-party suites register via `[project.entry-points."novafabric.eval_suites"]` in their `pyproject.toml`. Any load errors for registered adapters are shown inline without crashing the command.

### nova eval card / nova eval score (experimental)

> **Experimental — NF-002 / NF-010, [ADR-0099](./decisions.md).**
> Evidence-grade evaluation: a **score is not a number — it is a signed record** binding
> `(value, evaluator-identity, subject-span-digest, verdict)`. Library + CLI are shipped
> behind the experimental label; the API may change and there is no dashboard UI yet.

An **eval card** is the reproducibility key for a score: it pins the exact evaluator
(judge model identity + endpoint reference, prompt version, rubric, dataset version,
human-agreement calibration), is content-addressed (`eval_card_digest` = sha256 over the
card's canonical JSON excluding its signature), and is Ed25519-signed with the local
keyring. A **score** is one line of an additive, optional `scores.jsonl` file (for a sealed
capsule, of its [score store](#score-store-experimental) file); a capsule without that file
remains valid.

```bash
# create → sign → register an evaluator
nova eval card new --source code --card-id exact-match --name "Exact Match" --out card.json
nova eval card sign card.json                       # local Ed25519 keyring; prints digest
nova eval card register card.json                   # into the eval-card registry (must be signed)
nova eval card show   exact-match@0.1.0             # card JSON + digest
nova eval card verify exact-match@0.1.0             # signature_ok / calibration → exit code
nova eval card verify exact-match@0.1.0 \
     --trusted-key signer.pub --require-signature   # against one pinned public key

# record and list evidence-grade scores
nova eval score add  --card exact-match@0.1.0 --subject sha256:<hex> \
                     --value true --value-type boolean --source code \
                     --name exact_match --capsule ./my-capsule      # or --scores-file scores.jsonl
nova eval score list --capsule ./my-capsule [--source judge] [--json]
```

`card new` options: `--source` (required; `human`, `heuristic`, `code` or `judge`), `--card-id`
and `--name` (required), `--version` (default `0.1.0`), `--prompt-version`, `--rubric`,
`--dataset` (dataset version/ref), `--out` (default: stdout). A `judge` card also needs
`--judge-model` and takes `--endpoint-ref` (default `env:NOVA_JUDGE_ENDPOINT`); its calibration is
recorded only when both `--human-agreement` and `--n` (> 0) are given, with `--metric` (default
`cohen_kappa`; `novafabric.judge.compute_kappa` returns Fleiss' kappa, which for two judges is
Scott's pi, not Cohen's kappa). These judge options are ignored for other sources. `card sign --identity`
picks the keyring identity (default: `<user>@<host>`) and `--out` writes elsewhere (default: overwrite the
input); `card verify --identity` picks the identity to verify with. `score add` also takes
`--subject-kind span|capsule` (default `span`) and an optional `--run-id`.

`nova eval card verify` exits non-zero on a broken signature, a missing local key
(no key for `--identity`, or a `key_id` mismatch → exit 2), or missing calibration on a `judge`
card. Verify never creates a key: before this fix, an `--identity` with no key in the keyring
(a typo, or a fresh verifier machine) generated and saved a new private key there.

A keyring key is not a trust anchor: without `--trusted-key`, a good signature prints
`valid under local key <fingerprint>, not pinned`, which shows only that a key on this machine
signed the card. `card verify --trusted-key PATH` takes a PEM file holding exactly one Ed25519
`PUBLIC KEY` (the form `nova verify --public-key` takes) and verifies against that key alone; the
keyring is not read, and `--identity` is refused alongside it. A signature that does not verify
under the pinned key, or an unsigned card, exits `1`. `--require-signature` makes the pin
mandatory: without `--trusted-key` it exits `2` before reading the registry or the keyring, and
it never falls back to a keyring key. An unreadable key file, or one that does not hold exactly one
Ed25519 public key, exits `2`. Use `--trusted-key … --require-signature` in CI gates. `nova eval score
add` refuses a `--card` ref that does not resolve to a registered eval card. Judge models
are referenced by identity + a configurable endpoint (`env:NOVA_JUDGE_ENDPOINT`); no
external URL is hardcoded. **A score in an unsealed capsule is part of its evidence:** the
score log (`scores.jsonl`) is covered by the capsule Merkle root, so an Evidence Bundle
built from that capsule (`nova export-evidence`) detects score tampering.

**What a sealed capsule accepts** (works today). A write that would change a file the seal covers
(one listed in the seal's per-file digests) is refused and nothing is written. A score given to the
capsule itself (`--capsule`, or its own `scores.jsonl`) goes to the score store, and `eval
import-inspect` writes nothing into a sealed capsule. `eval score add` refuses any other file in a
sealed capsule. Library writers may still add a file the seal does not cover: `nova verify` lists it
as added after sealing and exports leave it out. A seal made before per-file digests, or one that
cannot be read, lets no writer change the capsule.

The rule follows the file, not how it is named. A `--scores-file` that leads anywhere inside a
sealed capsule (a subdirectory, a linked directory, a path with `..`) is checked the same way,
and nothing is ever written into `.seal/`.

### nova eval score config (experimental)

> **Experimental — [ADR-0117](./decisions.md).** The
> **score-configuration catalog**: named, reusable, **immutable, content-addressed**
> definitions of what a valid score for a given metric `name` looks like, so scores
> under one name are coherent and comparable across capsules. Fully additive: the
> `Score` record and `scores.jsonl` are unchanged, and a metric without a config is a
> *free score* — exactly the previous behavior.

A `ScoreConfig` declares a metric's `value_type` (`boolean` | `categorical` | `numeric`
— the same vocabulary as `Score.value_type`), plus the allowed `categories` (optionally
ordinal-ranked, e.g. `bad=0 < ok=1 < good=2`) or the inclusive numeric range with an
optional direction (`higher-better` | `lower-better`). Configs live in the local
registry SQLite (no server, no internet); each is pinned by a `sha256:` `content_digest`
over its canonical definition body (wire contract:
[`schemas/score-config-v0.schema.json`](../schemas/score-config-v0.schema.json)).

```bash
# declare metric shapes (immutable; a changed body bumps the version, never edits)
nova eval score config add --name helpfulness --value-type categorical \
    --description "How helpful the turn was." \
    --category bad:0 --category ok:1 --category good:2
nova eval score config add --name toxicity --value-type numeric \
    --description "Lower is better." --min 0 --max 1 --direction lower-better
nova eval score config add --name grounded --value-type boolean \
    --description "True iff every claim is supported."

nova eval score config list [--all] [--json]    # latest per name; --all = every version
nova eval score config get  toxicity@1          # canonical JSON (also: bare name, sha256:<hex>)
nova eval score config show toxicity            # human view + version history

# opt-in enforcement on the append path (default OFF — free scores stay legal)
nova eval score add --card tox-scan@0.1.0 --subject sha256:<hex> \
    --value 0.3 --value-type numeric --source code --name toxicity \
    --scores-file scores.jsonl --validate-scores
```

`config add --label TAG` (repeatable) attaches a free, advisory catalog tag.

Re-registering an **identical** body is a no-op (same digest, same version).
`nova eval score add --validate-scores` resolves the latest config for `--name` and
refuses the append (`exit 1`, nothing written) when the score's `value_type` disagrees,
a categorical value is not in the allowed set, or a numeric value falls outside the
inclusive `[min, max]`. Without the flag — or when no config governs the name — the
score is appended unchanged. Because a config is immutable and content-addressed, an
aggregate ("avg `helpfulness` over 500 capsules") can pin the exact `content_digest` it
was computed against, making cross-capsule comparability reproducible evidence.
Today that pin is wired into dataset experiments: `nova experiment run --score-config`
records the digest and `nova experiment compare` reports comparability keyed by it
(experimental, ADR-0117 P4 — see the `nova experiment` section).

### nova eval contamination-check (experimental)

> **Experimental — NF-028, [ADR-0108](./decisions.md).** Flags a capsule that
> was run against a *contaminated* or *superseded* benchmark version (contamination silently inflates eval
> scores). Detection/flagging only — no remediation.

```bash
# check a capsule's dataset_provenance facets (recorded status only)
nova eval contamination-check ./my-capsule

# resolve against a configurable known-bad hash registry (no default URL)
nova eval contamination-check ./my-capsule --registry known-bad.json --json
```

Reads the additive `dataset_provenance` facets stored under the capsule's
`extensions/dev.novafabric.dataset-provenance/` namespace (schema
[`schemas/dataset-provenance-v1.schema.json`](../schemas/dataset-provenance-v1.schema.json)) — each carrying
`name`, `version`, `dataset_hash`, `split_hash`, and `status` ∈ `current|superseded|contaminated|unknown`. The
`--registry` JSON (`{"contaminated": [...], "superseded": [...]}` of `sha256:` hashes) upgrades a facet's status
when a dataset/split hash matches; the registry never downgrades a facet's recorded severity.

The check **fails closed**: a facet file that cannot be read, is not JSON, or does not validate against the
schema (for example a missing `name` or a `status` outside the four values), and a facet namespace that is a
file rather than a directory, each produce an `invalid` row with a `reason` (a *Reason* column in the table, a
`reason` field in `--json`). No registry can clear it. (Fixed 2026-10-22: a malformed facet used to be skipped
silently, so a capsule whose only facet was unreadable reported no facets and exited `0`.) Dataset names and
versions are printed as text: a `[` in either is shown as written, never read as Rich markup.

Hashes are compared in one canonical form, `sha256:<lowercase hex>`: a facet or registry hash written in upper
case, without the `sha256:` prefix, or with surrounding whitespace still matches. A value that is not 4–64 hex
digits after that makes the facet `invalid` (in the registry it is a usage error, exit `2`). Also `invalid`: a
facet with a duplicate JSON key, a subdirectory in the namespace (the namespace is flat; a facet one level down
would never be checked), a facet that is a symlink, a FIFO or a device, a facet over 1 MiB, and a namespace or
`extensions/` directory that is a symlink. Facet files match `*.json` case-insensitively (`m.JSON` is read).

**Exit codes:** `4` when any dataset is contaminated, superseded, or `invalid` (CI-gateable), `0` when all are
current/unknown, `2` on a usage error.

### nova eval import-inspect / export-inspect (experimental)

> **Experimental — NF-024, [ADR-0108](./decisions.md).** Score-level bridge
> between [Inspect AI](https://inspect.aisi.org.uk) (UK AISI) JSON eval logs and NovaFabric's
> evidence-grade `scores.jsonl`. Pure stdlib JSON parsing against the documented Inspect log structure —
> **no `inspect-ai` dependency**. The Solver-steps → span-tree import and byte-equal native round-trip
> from the NF-024 spec remain *planned*.

```bash
# import an Inspect JSON eval log's scorer results into a capsule's score log
nova eval import-inspect ./logs/hello.json --capsule ./my-capsule

# export a capsule's scores.jsonl as an Inspect-compatible JSON log
nova eval export-inspect ./my-capsule --output inspect-log.json   # or stdout
```

**Sealed capsules** (works today): `import-inspect` writes nothing into a sealed capsule. Its
scores go to the [score store](#score-store-experimental); the import record (with the unmapped
fields) and the dataset facet are not written, and the command says so, so import before sealing
to keep them. A `--capsule` directory inside a sealed capsule exits 2. The `.eval` archive
importer refuses every sealed capsule.
A capsule that holds a symlink, or a `--capsule` path that is itself one, is refused the same way:
nothing is written through it or beside it.

**Input bounds** (works today): the log must be a regular file of at most 256 MiB, nested no more
than 512 levels; otherwise the command exits 2 and writes nothing.

**Import** maps each sample scorer result (and each aggregate `results` metric) to a typed `Score`:
Inspect `"C"`/`"I"` verdict strings stay `categorical` (no lossy coercion), numbers become `numeric`,
booleans `boolean`; `model_graded_*` scorers map to `source: judge`, everything else to `source: code`.
Every imported score is provenance-stamped — `evaluator_id: inspect-ai:<scorer>` plus a synthetic
content-addressed `eval_card_digest` derived from the foreign scorer identity + mapping version (it is
*not* a signed NovaFabric eval card). The mapping is versioned and only pinned Inspect log versions are
accepted; an unsupported `version` errors naming it. **Nothing is dropped silently:** Inspect fields with
no `Score` target are preserved in `extensions/org.inspect/import.json` (`unmapped`), and content-bearing
fields (prompts, outputs, transcripts, sample `metadata`, and a scorer's `answer` / `explanation` /
`metadata` / `history`) are enumerated by name in `omitted` but never copied (ADR-0021 §4).
The same holds for the run configuration an author writes by hand (`task_args`, `solver_args`,
`model_args`, `model_generate_config`, header `metadata`, `scorers`), a sample's `error` (a traceback
holds the prompt it died on), `files`, `setup` and `sandbox`, and any other structured value outside a
short allow-list (`revision`, `packages`, `config`, `model_usage`, `role_usage`, `limit`); a sample with an
`error` is kept visible as `samples[n].errored`. A categorical score value over 64 characters is text, not a
verdict: no score is made and it is named in `omitted`. Everything that is copied, scorer names and
categorical values included, is first masked with the capsule secret scanner's rule pack, which also
recognises a token next to a terminal colour code. Scorer names, metric names or keys that mask to the
same string are numbered (`~2`) so none replaces another. That scanner is a pattern match: it does not find
personal or confidential data, so review a log before importing it. Tested against logs shaped like
Inspect's own, not yet against logs written by Inspect itself.
The log's dataset name is also recorded as an NF-028 `dataset_provenance` facet (status `unknown` — Inspect
logs carry no content hashes).

**Export** produces an Inspect-shaped JSON log from the capsule's `scores.jsonl`, reading a correction in
place of the score it supersedes (ADR-0119): one sample per span
subject, per-scorer aggregates under `results.scores` (booleans → `accuracy`, numerics → `mean`), and
NovaFabric identities carried in score `metadata` under `dev.novafabric.*` keys. A capsule imported from
Inspect restores the preserved task/model/run-id header; a capsule without scores exports a valid empty
log. **Exit codes:** `0` on success, `2` on a usage error (missing/invalid log, unsupported version,
not a capsule directory).

### nova eval offline (experimental)

> **Experimental — NF-009, [ADR-0099](./decisions.md).** Trace-first
> structural checks over an already-stored capsule that run with **zero model calls** and emit a `code`
> score bound to the capsule Merkle root.

```bash
# did the run exercise every declared tool? (reads tool-calls.jsonl)
nova eval offline --capsule ./my-capsule --check coverage --declared-tools search,fetch,write [--emit-score]

# do recorded outputs satisfy a JSON-schema contract?
nova eval offline --capsule ./my-capsule --check contract --schema out.schema.json [--field output] [--emit-score]

# does a recorded input transform preserve a recorded invariant? (declarative check-spec)
nova eval offline --capsule ./my-capsule --check metamorphic --spec check-spec.yaml [--emit-score]
```

`contract` validates `--field` (default `output`) of each record in `--records-file` (a JSONL file
inside the capsule, default `tool-calls.jsonl`). `--json` prints the score as JSON.

A check with nothing to check exits **2** and emits no score: `contract` with no records (for example
a mistyped `--records-file`), `metamorphic` with no two records to compare, or a `--declared-tools`
value that names no tool.

`--emit-score` appends the resulting score to `<capsule>/scores.jsonl`, so it is covered by the capsule
Merkle root (see `nova eval score`); a `scores.jsonl` the capsule's seal covers is refused (exit 2),
and the check without `--emit-score` still runs on it. Because the capsule is already on disk, these checks spend **zero
tokens** — they are pure arithmetic/validation over recorded events.

The `contract` schema is validated **offline**: a `$ref` resolves only inside the `--schema` file
itself (`#/$defs/...`, anchors, embedded `$id` subschemas) or to the bundled JSON Schema
meta-schemas. A `$ref` to anything else — `http(s)://`, `file://`, a sibling file, or a URI relative
to a remote `$id` — is never fetched or read; when a record reaches one, the command exits **2**
with a `--schema` usage error and emits no score (inline the referenced definitions under `$defs`
instead).

The `metamorphic` check is driven by a declarative check-spec
([`schemas/features/metamorphic-check-v0.schema.json`](../schemas/features/metamorphic-check-v0.schema.json)):
records whose *input* collapses to the same value under `transform` form metamorphic pairs, and every
pair's *output* must satisfy `invariant`. Example `check-spec.yaml`:

```yaml
records_file: tool-calls.jsonl   # where the (input, output) records live (default)
input_field: input               # record field forming the pairing key (default)
output_field: output             # record field the invariant is asserted over (default)
transform: [lower, strip]        # identity | lower | strip | collapse_whitespace | remove_punctuation
invariant: equal                 # equal | equal_normalized | numeric_close | length_within
tolerance: 0                     # slack for numeric_close / length_within
```

A passing check means equivalent inputs produced consistent outputs (a zero-token consistency/robustness
signal); it emits a boolean `code` score. A malformed spec or unknown transform/invariant exits `2`.

### nova eval suite-chain verify \<document\> [--root DIR] [--capsule DIR] [--json] (experimental)

> **Experimental — NF-230, [ADR-0154](./decisions.md) D4.** Walks a suite-provenance document
> suite → tasks → scorers and flags a missing or altered scorer or task. Verify only: it runs no
> task, scorer or judge and writes nothing. Evidence only: it does not certify the benchmark, the
> scorers or the scores (the line is printed on every report).

The document is JSON (1 MiB cap; unknown fields, duplicate keys and nesting too deep to read are
refused, exit `2`):

```json
{"suite_id": "my-suite", "suite_version": "1.0.0",
 "tasks":   [{"task_id": "arith", "task_digest": "sha256:…", "dataset_version_ref": "arith@v1",
              "scorers": ["exact-match", "judge-rubric"], "ref": "tasks/arith.jsonl"}],
 "scorers": [{"scorer_id": "exact-match", "scorer_kind": "code", "scorer_digest": "sha256:…",
              "ref": "scorers/exact_match.py"},
             {"scorer_id": "judge-rubric", "scorer_kind": "judge", "scorer_digest": "sha256:…",
              "calibration_card_digest": "sha256:…", "ref": "scorers/judge_rubric.md"}]}
```

```bash
nova eval suite-chain verify suite.json --root suite/ --capsule runs/01HX.../
```

What it checks:

- **structure** — every scorer a task names is declared, ids are unique, and a `judge` scorer names
  its `calibration_card_digest`;
- **digests** (`--root`) — each `ref`, relative to the root, is re-hashed (no link followed, regular
  files only) and compared with `task_digest` / `scorer_digest`: a mismatch is an altered task or
  scorer, an absent file a missing one, a link or a path outside the root is refused;
- **score binding** (`--capsule`) — each record in the capsule's `scores.jsonl` is walked to the
  scorer whose `scorer_id` equals its `evaluator_id`: the `source` must match `scorer_kind`, a judge
  score's `eval_card_digest` must be the scorer's calibration card, and the scorer must belong to a
  task. An evaluator the suite does not declare breaks the chain (its id is not printed).

Exit codes: `0` intact (every link checked, none broken); `1` broken; `2` input error (the document,
`--root`, `--capsule` or `scores.jsonl` cannot be read or is invalid); `3` incomplete — nothing is
broken but something was not checked: without `--root` no digest is re-hashed, without `--capsule`
(or with a capsule that has no scores) no score is walked, and an entry with no `ref` keeps its digest
unchecked. `--json` carries the same report and exit code, plus a `provenance_digest` (SHA-256 of the
document's canonical JSON). **Future design:** the `facets.eval_suite_provenance` capsule facet,
sealing it into the attestation, and a per-score task reference.

### nova diff \<name@v1\> \<name@v2\>

Show field-level differences between two registered versions of an asset.
Both arguments must contain `@` to trigger asset diff; otherwise capsule diff is used (see above).

### nova diff --media (experimental, ADR-0148)

> **Experimental — NF-170.** Compares two runs' **media parts** by exact `sha256`, and
> optionally by a perceptual hash, classifying each pair
> `identical` | `near-duplicate` | `changed` | `added` | `removed`.

```bash
nova diff --media runs/run-01/ runs/run-02/
nova diff --media --perceptual runs/run-01/ runs/run-02/ --json
```

Options:
- `--media` — compare media parts instead of the usual capsule fields
- `--perceptual` — additionally compare `changed` pairs by pHash (**opt-in**; exact remains the default)
- `--hamming N` — near-duplicate distance for `--perceptual`, default `10` of 64 bits
- `--json` (or `--output-format json`) — emit the media diff as JSON

⚠ **`changed` needs an identity that content cannot supply.** Content hashes alone give only
`identical` / `added` / `removed` — a changed part hashes differently, so it looks like a
removal plus an addition. Parts are therefore paired **positionally**, which is an assumption
about the two runs rather than a fact about them, and the basis is reported as `pairing` rather
than left implicit.

⚠ **Perceptual comparison needs an image decoder, which is not a declared dependency.** Where
one is unavailable, `--perceptual` exits `2` rather than returning exact-only results — that
would report "no near-duplicates" about a check that never ran. A pair that could not be
compared stays `changed` and carries the reason in `perceptual_unavailable`; it is never
promoted to `near-duplicate` on missing evidence.

⚠ **An image with too little low-frequency structure is not compared perceptually.** A flat
fill or a purely high-frequency pattern hashes like every other one, so any answer would be a
coincidence — such pairs are reported unavailable, not near-duplicate.

Exit codes: `0` (rendered, whatever the classifications — it reports, it does not gate),
`2` (missing capsule, a `model-calls.jsonl` that is present but cannot be read — a symlink,
FIFO, directory or a file the process may not read; it is never followed — or `--perceptual`
with no decoder available). An absent `model-calls.jsonl` is a capsule with no media parts.

### nova diff --significance (experimental)

> **Experimental — NF-007, [ADR-0099](./decisions.md); extends
> [ADR-0080](./decisions.md).** Compares two run sets by
> **statistical significance, not raw delta**, so a single-run dip cannot fire a regression gate.

Reads a boolean pass/fail metric from stored `scores.jsonl` files (or capsule directories) and computes a
Wilson interval per side plus a Wald SPRT over the candidate sequence, yielding a three-valued verdict
(`accept_h0` / `accept_h1` / `continue`). It is **offline and zero-token** — pure arithmetic over
already-recorded outcomes; the workload is never re-run.

```bash
nova diff --significance \
    --baseline base/scores.jsonl --candidate cand/scores.jsonl \
    --metric task_pass [--p0 0.9 --p1 0.7 --alpha 0.05 --beta 0.05] [--json]
```

`--json` and `--output-format json` are the same switch here as everywhere in `nova diff`.

**Record order does not matter** (also for `nova experiment compare` and the evidence gate): the SPRT's
likelihood ratio and Wald boundaries are read once over **all** candidate outcomes, with no early stop,
because a score file or a dataset has no order a verdict may depend on. The error bounds are unchanged
(false `accept_h1` ≤ α/(1−β), false `accept_h0` ≤ β/(1−α)). `llr` is the total over all outcomes.
`nova assure-alarm check` and `--significance-gate` read time-ordered results and still stop at the
first boundary, newest first.

Exit codes: `0` = `accept_h0`/`continue` (no block), **`3` = `accept_h1`** (significant regression — gate
CI on this), `2` = usage error (unknown metric, non-boolean metric, or invalid SPRT parameters).
`--baseline`/`--candidate` accept either a `scores.jsonl` path or a capsule directory (reads
`<dir>/scores.jsonl`). Known limitation: the SPRT assumes i.i.d. Bernoulli outcomes; correlated
early-token cascades violate this (see ADR-0080). Related shipped surfaces: `nova eval offline`
(zero-token structural checks) and `nova promote direct --significance-gate` (which can also read its
sequence from a `scores.jsonl`).

### nova experiment run | list | show | compare (experimental, ADR-0120)

> **Experimental — [ADR-0120](./decisions.md).** Run a target command
> across **every item** of a pinned local JSONL dataset (one Run Capsule per item — the capsule
> invariant is untouched) and record an **immutable, content-addressed `Experiment`**
> (`schemas/experiment.schema.json`). Compare two experiments per item and in aggregate; the verdict
> is produced **verbatim** by the shipped ADR-0080 significance gate, so CI fails only on a
> *statistically significant* regression. Fully local, offline, zero-token (scores come from the
> built-in exact-match `code` scorer — no model call, ever).

The dataset is a JSONL file, one item per line:

```json
{"item_id": "q-001", "input": "What is 2+2?", "expected": "4"}
```

`item_id` is the A/B alignment key; `expected` (optional) drives the built-in boolean exact-match
score over the item capsule's recorded stdout (stdout that is not UTF-8 scores `false`; stdout over
64 MiB, or a link in its place, makes the item an `error`). Loading pins `dataset_hash` (sha256 of the file
bytes) and `split_hash` (sha256 of the ordered `item_id` sequence) into the record **and** into
each item capsule's ADR-0108 dataset-provenance facet, so per-item contamination checks keep
working.

```bash
# run: one capsule per item; {input}/{item_id}/{expected} placeholders are substituted
nova experiment run --dataset items.jsonl --target my-agent@1.2.0 -- \
    python agent.py --question "{input}"

# read side
nova experiment list [--json]
nova experiment show <experiment_id> [--json]

# A/B diff: exit 3 on a statistically significant regression (ADR-0080, verbatim)
nova experiment compare <baseline_id> <candidate_id> --metric exact_match \
    [--p0 0.9 --p1 0.7 --alpha 0.05 --beta 0.05] [--json] [-o comparison.json]

# CI gate in one shot: run the candidate and compare against a stored baseline
nova experiment run --dataset items.jsonl --target my-agent@1.3.0 \
    --baseline <baseline_id> -- python agent.py "{input}"

# ADR-0117 D4 aggregation pin: record the score-config digest the aggregate was computed under
nova experiment run --dataset items.jsonl --target my-agent@1.3.0 \
    --score-config exact_match@1 -- python agent.py "{input}"
nova experiment compare <baseline_id> <candidate_id> --require-comparable
```

**Item counts.** The record's `item_counts` holds `attempted`, `errored`, `not_evaluated` (the run
did not error but has no score, for example an item without `expected`) and `scored`;
`attempted` is the sum of the other three. An aggregate covers the scored items only, so read its
value next to these counts. `run` and `show` print them; records written before the field existed
have no `item_counts`, and `show` derives the same numbers from their runs. A NovaFabric release
without the field cannot load a record that has it.

**Score-config pin (experimental, ADR-0117 P4).** `run --score-config NAME[@VERSION]|sha256:<hex>`
resolves the ref **read-only** against the local score-config catalog (`nova eval score config`)
*before any item runs*, and records the resolved `score_config_ref` (`name@version`) plus
`score_config_digest` on the experiment. The config must govern the `--metric` name and be
`boolean` (the built-in exact-match scorer); an unresolvable, mismatched, or tampered ref exits `2`
with nothing captured — a requested pin is never silently dropped. Every comparison carries a
`score_config` block keyed by digest: same digest ⇒ `comparable: true`; different digests ⇒
`comparable: false` (both digests + a message — the aggregates are **not** directly comparable);
either side unpinned ⇒ `comparable: null` ("not pinned" — never assumed). The block is reported,
not gated: exit codes stay the ADR-0080 contract unless `--require-comparable` (on `compare`, or on
`run --baseline`) is set, which exits `2` for anything but `comparable: true`.

Further `run` options: `--target-kind asset|prompt|agent` (default `agent`) and `--target-label
LABEL` (the deployment label the ref was resolved through) are recorded on the experiment;
`--dataset-name` (default: the file stem) and `--dataset-version` (default: the first 12 hex of the
content hash) label the pinned dataset; `--timeout SECONDS` bounds each item; `--out, -o PATH`
also writes the finalized record to a file.

**Maskers (experimental, ADR-0135).** Each item capsule is masked by `.novafabric/masking.yaml`
from the directory you run the command in, as `nova capture` there would mask it. An item with an
`expected` value whose output a masker changed is **not scored**: it keeps `status: ok`, records
`not_scored: masked_output` with no `score_ids`, and counts in no aggregate or pass rate, neither
as a pass nor as a fail. `run` and `show` report it, and `compare` lists it as unmatched. A config
or masker that cannot be loaded exits `2` before any item runs.

Records live under `./.novafabric/experiments/` (override: `--experiments-dir` /
`NOVAFABRIC_EXPERIMENTS_DIR`); item capsules under `./.novafabric/runs/` (override: `--runs-dir`).
A finalized experiment is **never mutated** — a re-run mints a new `experiment_id`, and the store
refuses overwrites (the record is created exclusively: an existing file, or a link at its name, is
refused, never written through). A store that cannot be written, or a stored record that is not
UTF-8 or not a regular file (a FIFO or device), exits `2` with a named error. Comparing experiments over **different** pinned datasets (any of
name/version/`dataset_hash`/`split_hash`) is a hard error, never a silent skew; items present on one
side only, errored items, and items without the metric are reported unmatched and excluded from the
SPRT sequences. When **no** item carries the metric on both sides (a mistyped `--metric`, a metric
only one experiment recorded) the comparison exits `2`: there is no evidence either way, and it is
not reported as "no regression". An item scored in the baseline with no score in the candidate (it
errored, for example) is a regression: exit `3`, its policy input says `regression_detected: true`,
and `per_item` shows it with a `baseline` value and a null `candidate`. `run` exits
`2` when no item was scored, and without `--baseline` when any item errored. The same exit `2` applies when an item the record says was scored
has no readable score record (its capsule was moved or deleted, or its `scores.jsonl` replaced): the
item is not quietly dropped from the pairs. The SPRT runs on **boolean** metrics only; a numeric metric reports
mean and drift in the `numeric`/`drift` blocks and never exits `3` on those. Exit codes: `0` = no significant
regression, **`3` = regression** (`accept_h1` on a boolean metric, or an item lost by the candidate), `2` = usage
error or nothing to compare. The comparison record
(`schemas/experiment-comparison.schema.json`) also renders a `regression_report`-shaped gate input
for the existing Rego regression gate (ADR-0003/0019) — no new gate engine.

---

## Asset lifecycle commands (v0.11.1)

### nova asset diff \<name@v1\> \<name@v2\>

Produce a unified diff of the spec JSON between two registered versions of the same (or different) asset.
Exits with code `1` if differences are found (and `1` if either ref is not registered) — useful as a CI gate.

```bash
nova asset diff fraud-model@1.0.0 fraud-model@2.0.0
nova asset diff my-agent@v1 my-agent@v2 --unified 5
nova asset diff fraud-model@1.0.0 fraud-model@2.0.0 --output-format json
```

Options:

- `--unified, -U INT` — lines of context in unified diff output (default: `3`)
- `--output-format unified|json` — `unified` (default) renders a coloured unified diff (any value other than `json` does the same); `json` returns a structured payload with `added`, `removed`, `changed` field maps and an `identical` boolean

**JSON output shape:**

```json
{
  "ref_a": "fraud-model@1.0.0",
  "ref_b": "fraud-model@2.0.0",
  "identical": false,
  "added":   { "dotted.field": "new-value" },
  "removed": { "dotted.field": "old-value" },
  "changed": { "dotted.field": { "from": "old", "to": "new" } }
}
```

Both arguments must use the `name@version` format.  If either version is not found,
the command exits `1` with a clear error message.

**Declared asset dependencies (C-1.3).** An asset spec may declare its
dependencies in the `dependencies:` field:

```yaml
novafabric_spec_version: "1"
asset_type: model
name: my-model
version: 1.0.0
spec:
  framework: pytorch
  artifact_path: s3://models/my-model/1.0.0
dependencies:
  - base-prompt@2.0.0
  - eval-dataset@3.1.0
```

When `nova register` processes the spec, a `depends_on` lineage edge
(confidence: `declared`) is written for each dependency.  These edges are
immediately visible to `nova lineage blast-radius <dep-ref>` and
`nova lineage provenance <asset-ref>`.

**Status at consumption (C-1.1).** When your SDK code calls
`record_asset_consumption(asset_ref, status, capsule_dir)` before using an
asset, the lifecycle status of the asset *at that moment* is stored in
`assets.jsonl` and propagated into the `facets.status_at_consumption` field
of the resulting `consumed` lineage edge.  This makes blast-radius queries
answer "was this asset already in `production` when run X consumed it?"

## Prompt versioning commands (experimental, ADR-0112)

Prompts as first-class, immutable, content-addressed registry versions. Every edit registers a
new version (never a mutation); each version's `content_hash` is a sha256 over the canonical
`{template, variables, config}` body, so a capsule reference
`prompt:<id>@<version>+sha256:<hex>` resolves to exactly one verifiable version. Stored in the
existing local SQLite registry — no new store, no schema change, fully offline. NovaFabric
records prompt evidence; it never renders templates or serves prompts to inference.

### nova prompt register \<prompt_id\> [--template TEXT | --file PATH] [--var NAME]... [--config JSON] [-m MSG]

Register a new immutable prompt version. The version number auto-increments per `prompt_id`;
re-registering identical content is idempotent (the existing version is returned, no new row).
Prints the replay-verifiable frozen reference.

A version number is never reused. The next number is one past the highest the registry has
ever issued for that `prompt_id`, counting unregistered versions from the status history, so
`prompt:<id>@<n>` keeps naming the content it named when it was first registered. A number
that was in production is refused outright (`VersionReuseError`, exit 1), the same guard
`nova register` applies to assets (ADR-0312). Each registration writes a `register` row to
the status history, bound to the new row's id and spec digest, with `cli-user` as the actor.

```bash
nova prompt register triage -t "You triage {ticket_body}." --var ticket_body -m "first cut"
nova prompt register triage -f messages.json --config '{"temperature": 0.2}'
```

Options:

- `--template, -t TEXT` — inline text-form template (exactly one of `--template`/`--file`)
- `--file, -f PATH` — template file; `.json` = chat-form array of `{role, content}` messages (`role` ∈ `system|user|assistant|tool`), anything else = text-form read verbatim
- `--var NAME` — declared placeholder name (repeatable); documentation/validation only — NovaFabric never renders. Mismatches between declared and used `{tokens}` print a warning, never block
- `--config JSON` — model-agnostic hints as a JSON object (`model`, `temperature`, `max_tokens`, ...). A `NaN` or `Infinity` value is refused (exit 1): JSON cannot represent it, so the content hash would not match the stored record
- `--message, -m MSG` — commit message (the version's "why")
- `--json` — print the raw record as JSON

### nova prompt get \<prompt_id\>[@\<version\>]

Fetch one version (latest when `@<version>` is omitted), frozen to version + content hash. The
printed `ref:` line is the exact `prompt:<id>@<version>+sha256:<hex>` form a Run Capsule
records. `--json` prints the raw record.

### nova prompt list [\<prompt_id\>] [--status STATUS]

Without an argument: one summary row per managed prompt (latest version, status, version
count). With a `prompt_id`: all versions of that prompt. `--status` filters by lifecycle
status.

### nova prompt history \<prompt_id\>

Chronological version log with created-at, status, content hash, and commit message.
`--json` prints the full version records.

### nova prompt diff \<prompt_id\>@\<a\> \<prompt_id\>@\<b\>

Structural diff of the canonical content triple (`template`, `variables`, `config`) between two
pinned versions. Exits `1` when the versions differ (CI-gateable), `0` when identical. Both
refs must pin a version.

```bash
nova prompt diff triage@6 triage@7
nova prompt diff triage@6 triage@7 --output-format json
```

Options:

- `--unified, -U INT` — lines of context in unified diff output (default: `3`)
- `--output-format unified|json` — `json` returns `added`/`removed`/`changed` dotted-path field maps and an `identical` boolean (same shape as `nova asset diff`)

**Promotion.** Prompt versions move through the standard lifecycle with the existing eval-gated
machinery — `nova promote direct triage@2 --to staging` works unchanged (ADR-0112 D3). A
dedicated `nova prompt promote <prompt_id>@<version> --to <status> [--force]` alias is also
available (works today, ADR-0112 P4): a thin, deliberate wrapper around `nova promote direct`
so prompts go through the exact same eval/policy gates and audit trail as any other asset —
it adds only a type check that refuses to "promote" a non-prompt asset through this surface.
Like `nova promote direct`, `--to production` is refused unless the `promote_direct` policy
action explicitly allows it (ADR-0312; `--force` does not bypass this) — use
`nova promote propose` + `nova promote approve` instead.

```bash
nova prompt promote triage@1.2.0 --to staging
nova prompt promote triage@1.2.0 --to production   # needs an explicit promote_direct allow
```

### Prompt composition (experimental, ADR-0115)

A prompt body MAY reference other registered prompt assets inline:

```
{{@prompt:<asset-name>@<selector>}}
```

where `<selector>` is an explicit integer version (`@3`) or a deployment label
(`@production`, `@latest` — ADR-0113). The reference splices in the referenced asset's
resolved body (textual inclusion only; referenced children must be text-form templates).
The composition graph is a **bounded acyclic DAG**: cycles, trees deeper than 8 levels,
and unknown references are rejected **at register time** with named errors — a malformed
composition never enters the registry. Each direct reference is snapshotted (the version +
content hash it resolved to at register time) into the version's frozen `composition` block.

### nova prompt compose \<prompt_id\>[@\<version\>|@\<label\>]

Resolve the full composition DAG for a prompt (latest version when bare) and print the
flattened, content-addressed `resolved_composition_manifest`: every transitively-included
prompt version + hash, the resolved DAG edges (what each label reference pointed at, at this
instant), the deepest resolution level, and the sha256 of the final assembled prompt.
Read-only — nothing is captured or written. Rebuilding from the manifest's pins reproduces
the assembled prompt byte-identically even after children are edited or labels move.

```bash
nova prompt compose triage-agent
nova prompt compose triage-agent@production --json
nova prompt compose triage-agent@9 --assembled
```

Options:

- `--json` — print the raw `resolved_composition_manifest` as JSON (validates against `schemas/resolved-composition-manifest.schema.json`)
- `--assembled` — print the fully spliced template instead of the manifest

### nova prompt tree \<prompt_id\>[@\<version\>|@\<label\>]

Print the composition DAG as an indented tree — each node shows the reference as written,
the version it resolved to, its content hash, and a `[label]` flag when pinned through a
deployment label. Read-only.

```bash
nova prompt tree triage-agent
```

```
triage-agent@9  aaaa0000…
├── system-preamble  @production → v4  11aa22bb…  [label]
│   └── org-header   @2 → v2  55ee66ff…
└── safety-footer    @7 → v7  33cc44dd…
```

*Capsule wiring (recording the manifest during `nova capture`) and replay verification are
planned (ADR-0115 P4) — today `compose`/`tree` and the register-time gate are shipped.*

---

## Deployment label commands (experimental, ADR-0113)

A **deployment label** is a mutable named pointer (`production`, `staging`, or any custom
lowercase name) from an asset name to exactly one immutable registry version. Labels are scoped
per asset: `production` on `prompt:triage` is unrelated to `production` on `prompt:router`.
Moving a label appends an audit row to the `asset_label_history` table (append-only —
`UPDATE`/`DELETE` are blocked by SQLite triggers); the current pointer is always the newest row.
The reserved label `latest` is auto-maintained (always the highest registered version: integer
prompt versions numerically, SemVer versions by SemVer precedence, so a `1.4.1` hotfix
registered after `2.0.0` leaves `latest` on `2.0.0`) and is never user-settable. Stored in the existing local SQLite registry — additive table, fully
offline, no new dependency.

**Resolution freeze.** A `<asset_type>:<asset_name>@<label>` reference (e.g.
`prompt:triage@production`) resolves at capture time to the concrete version + content hash,
recorded as a `resolved-asset-ref` record (`schemas/resolved-asset-ref.schema.json`), so a
capsule stays deterministically replayable even after the label later moves. The library API is
`novafabric.registry.labels.resolve_asset_ref()`. A captured program records the version it
resolved with [`record.asset(ref)`](python-api.md#recordassetref); a `nova capture` flag that
does so is planned (ADR-0113 P2).

Assets are named `[<asset_type>:]<asset_name>` — the type prefix is optional but recommended
(e.g. `prompt:triage`). An asset name is not unique across types, so with a prefix `get`,
`list` and the resolution freeze only follow a label whose target is a version of that type:
`prompt:triage@production` does not resolve when `production` points at a `dataset` version
of `triage`.

### nova label set \<asset\> \<label\> \<version\> [--reason TEXT] [--json]

Point a label at an existing immutable version, appending an audit row. Fail-closed: the target
version must exist (no row is written otherwise); setting `latest` errors; mixed-case label
names are rejected, never lowercased. Re-pointing a label at its current target is a no-op.

```bash
nova label set prompt:triage production 4
nova label set prompt:triage production 3 --reason "rollback: v4 regressed on eval GAIA"
```

Options:

- `--reason, -r TEXT` — free-text note recorded on the move (shows in `history`)
- `--json` — print the full move record (`move_id`, `previous_version`, `content_hash`, …)

### nova label get \<asset\> \<label\> [--json]

Resolve a label to its current target version + content hash.

```bash
nova label get prompt:triage production      # → production → 4  (1a77…)
nova label get prompt:triage latest --json
```

### nova label list \<asset\> [--json]

All labels on an asset and their current targets — the auto-maintained `latest` first, then
explicit labels alphabetically.

```bash
nova label list prompt:triage
```

### nova label history \<asset\> [\<label\>] [--json]

The append-only label-move audit log, newest first: when each move happened, `previous →
target`, who moved it, and why. Answers "when did production point at the poisoned version,
and who moved it there?". Reasons, principal names and versions print exactly as stored, in
every `nova label` table and message: square brackets in them are shown, never read as Rich
styling.

```bash
nova label history prompt:triage
nova label history prompt:triage production --json
```

### Protected labels — maker-checker moves (experimental, ADR-0114)

A **protected label** is a deployment label whose reassignment requires two distinct
principals: a *maker* proposes the move, a *checker* approves it. Direct `nova label set`
on a protected label is refused with guidance. Both steps are Ed25519-signed with the
per-identity keyring (ADR-0058: `~/.config/novafabric/keyring/`) and **verified against the
same signer trust list `nova promote` uses** (ADR-0312: `NOVAFABRIC_PROMOTE_SIGNERS`, default
`$NOVAFABRIC_HOME/promote-signers.yaml`): the maker's key must be bound to `--identity` with
the `proposer` role, the checker's with the `approver` role. **No key is ever created on
this path** — naming a new `--identity` cannot mint a second key; create keys explicitly with
`nova promote keygen --identity NAME` and have an operator add the printed entry to the
trust list. Self-approval is refused by **bound** identity and key fingerprint, the stored
maker signature is re-verified at approve time (an edited move, or a maker removed from the
list, is refused), and only approvals that verify against the current list count toward
`required_approvals`. A missing trust list refuses both steps (fail closed). The applied move lands in
the same append-only `asset_label_history` audit table, reusing the pending move's ULID as
its `move_id`. Free (unprotected) labels are completely unchanged. Fully offline; the
optional `--policy-ref` Rego gate (ADR-0019) fails closed if the policy file is unreadable: it
must be a regular file (not a FIFO or device) of at most 1 MiB of UTF-8 text, or the move stays
pending with the approval recorded.

**Relaxing a protection is maker-checker too** (ADR-0114 Amendment 2). Removing protection
(`--unprotect`), lowering `--required-approvals`, or replacing or dropping an existing
`--policy-ref` on a protected label does **not** apply: `nova label protect` records a signed
pending *protection change* (maker = `--identity`, `proposer` role) and the protection stays
in force until as many distinct trust-listed checkers as it currently requires approve it with
`nova label approve-move`. A change proposed against a configuration that has since changed is
`superseded` and never applies. Protecting a free label, raising `--required-approvals`, or
adding a `--policy-ref` is still a single-actor action. Before this, one person could
unprotect, move, and re-protect a label with three exit-0 commands.

### nova label protect \<asset\> \<label\> [--required-approvals N] [--policy-ref PATH] [--note TEXT] [--unprotect] [--identity NAME] [--json]

Mark a label protected, or raise its protection; this applies at once. Protecting an
already-assigned label does not move it — it only governs future moves. Config changes are
append-only events; the active setting is the newest one.

On a protected label, a **relaxation** (`--unprotect`, fewer `--required-approvals`, or a
different or removed `--policy-ref`) is proposed, not applied: the command prints (or with
`--json` returns) a pending protection change id, signed by `--identity` (an existing keyring
key bound with the `proposer` role; default: the OS user). Approve it with
`nova label approve-move <asset> <label> <change-id>`. Exit codes for a relaxation: `0`
proposed, `1` usage/state error or missing key, `3` maker-side trust-list or signature failure.

```bash
nova label protect prompt:triage production
nova label protect prompt:triage production --required-approvals 2 --note "gates live traffic"
nova label protect prompt:triage production --unprotect --identity alice   # proposes; needs approvals
```

### nova label propose-move \<asset\> \<label\> --to \<version\> [--reason TEXT] [--identity NAME] [--json]

Maker step: create an Ed25519-signed pending move. The label does **not** move. Fail-closed:
the signer trust list must exist, `--identity` must name an existing keyring key bound to it
with the `proposer` role, the target version must exist, the label must be protected (free
labels use `set`), and at most one pending move per `(asset, label)` may exist at a time.
`--identity` defaults to the OS user.

The signature covers the move id, `asset:label`, `from → to` versions, the proposal time and
the SHA-256 of the target version's registered spec (`spec_sha256`, pre-image tag
`label-move/v2`) — the **content**, not only the version string. Releases up to v0.107.0
signed the version alone, so content swapped under the proposed version before approval
(a direct registry edit, or `unregister` + `register` under the same version) was applied
with the original sign-offs.

```bash
nova label propose-move prompt:triage production --to 8 --reason "v8 passed the eval gate"
```

### nova label approve-move \<asset\> \<label\> \<move_id\> [--reject] [--note TEXT] [--identity NAME] [--json]

Checker step: approve (or `--reject`, terminal) a pending move — or a pending protection
change, when the id names one. A protection change applies (atomically, as a new protection
event whose note names the change and its approvers) once trust-verified approvals from
distinct bound identities reach the `required_approvals` of the protection that was in force
when it was proposed; the same signer, re-verification and SoD rules apply. Before anything is
recorded, the checker's key must exist and be bound to `--identity` with the `approver` role,
the maker's stored signature is re-verified (approve only), and SoD compares the **bound**
identities and key fingerprints. When trust-verified approvals from distinct bound identities
reach `required_approvals` **and** the policy gate allows, the label is reassigned atomically
with its audit row. A duplicate approver is recorded but counts once; a stored approval that
no longer verifies (for example one made before the trust-list binding) is kept but never
counted. A pending move whose maker no longer verifies cannot be approved — a trusted checker
can `--reject` it to free the label for a new proposal.

Both re-verifications run over the target version's content **as it is now**: if its spec
changed since the move was proposed, approve is refused with exit `3` (the label stays put),
and an approval signed over different content is never counted. A move proposed before
content binding (the v1 pre-image) is refused the same way — `--reject` it and propose again.
A target version that no longer exists refuses approve with exit `1`; `--reject` still works.

Exit codes (propose-move / approve-move, consistent with `nova promote`): `1` usage or state
error, missing keyring key, or self-approval; `3` maker-side trust-list or signature failure;
`4` checker-side trust-list or signature failure.

```bash
nova label approve-move prompt:triage production 01J2Q8ZK7M4YZ2K7N9DPBYK2WX --identity bob
nova label approve-move prompt:triage production 01J2Q8ZK7M4YZ2K7N9DPBYK2WX --reject --note "regressed"
```

### nova label status \<asset\> [--label L] [--json]

Protection config, current label targets, all recorded moves (pending and terminal), and all
protection changes (`protection_changes` in `--json`) for an asset.

```bash
nova label status prompt:triage
nova label status prompt:triage --label production --json
```

### nova report [--format {markdown,json,html,pdf}] [--output FILE]

Generate an asset inventory report. Defaults to Markdown on stdout.
Use `--output` to write to a file. Valid `--format` values: `markdown` (default), `json`, `html`, `pdf`. Tab-completion available via `nova --install-completion`.
The file is written as UTF-8. An `--output` that is a directory, sits under a missing
directory or cannot be written exits 1 with `Cannot write the report to <path>: <reason>`;
no directory is created for you.

**`html`** ([ADR-0201](./decisions.md); **works today**) — one
self-contained page (no JS, no external requests) with an assets-by-type inline-SVG chart, the
inventory table, and the canonical JSON embedded for machine consumption.

**`pdf`** (**works today**, optional dependency) — the same page rendered through WeasyPrint.
Requires the optional extra (`pip install 'novafabric[compliance]'`) and `--output`; without the
extra the command exits with the install hint instead of failing cryptically. WeasyPrint also
needs system libraries (Pango, GObject) that pip does not install; when they cannot be loaded
the command exits 1 naming them and suggesting `--format html`.

```bash
nova report --format html --output inventory.html
nova report --format pdf  --output inventory.pdf   # needs novafabric[compliance]
```

### nova validate \<path\>

Smart routing:

- If `path` is a **directory containing `capsule.yaml`**: validates the run capsule
  against `run-capsule.schema.json`, `environment.schema.json`, and `secret-redaction.schema.json`,
  and checks all required files exist. A capsule whose manifest carries
  `metadata.capture_tampered` (the recorded workload replaced a capsule path with
  a link or special file during `nova capture`) fails validation (exit 1). So
  does a capsule that holds a symlink, FIFO, socket or device anywhere in its
  tree, at any depth and whenever it was planted: each is named on its own
  `✗ <path>: a <kind> inside the capsule` line (the first 20, then a count).
  Nothing is followed or opened, so a FIFO cannot hang `nova validate`.
  A capsule whose capture stopped part way fails too (exit 1, **works today**):
  its `capsule.yaml` still carries `metadata.capture_incomplete`, because the
  `nova capture` process was killed or a write failed (for example with the disk
  full) before the final manifest was written. See
  [If a capture stops part way](./architecture/run-capsule.md#if-a-capture-stops-part-way).
  A capsule-root JSONL stream whose last line is a partial record fails as well
  (`✗ <stream>: the last line is a partial record ...`). A whole line that is not
  valid JSON depends on the stream (**works today**): in `scores.jsonl`,
  `comments.jsonl`, `attestations.jsonl` and `lineage.jsonl` it fails validation
  (exit 1, `✗ <stream>: N line(s) are not valid JSON (first at line M); a strict
  stream holds only whole JSON records`). The score and comment readers, `nova diff`
  and the query indexer refuse a `scores.jsonl` or `comments.jsonl` holding such a
  line; `attestations.jsonl` is strict because its records are evidence written only
  by its append path. The check is for JSON only: a line that is valid JSON but not a
  valid score or comment record still validates (`lineage.jsonl` lines are also
  checked against the lineage-edge schema). Each strict stream is checked by name,
  however many other streams the capsule holds, and one that is present but cannot
  be read fails too (`✗ <stream>: present but unreadable (...)`).
  In any other capsule-root `*.jsonl` stream it is a warning
  (`⚠ <stream>: N line(s) are not valid JSON (first at line M)`) and validation
  still passes (exit 0), because those readers skip the line. Releases before this
  change only warned for every stream.
- If `path` is a **directory without `capsule.yaml`** (or `replay_result.yaml`): exit 1
  with one line. When the directory holds capsule streams (`trace.jsonl`,
  `model-calls.jsonl`, …) it is reported as an incomplete capsule — the capture
  stopped before it wrote the manifest; otherwise as not a capsule directory.
- If `path` does not exist but is a **run id**, the capsule of that id is validated,
  resolved in `$NOVAFABRIC_CAPSULE_DIR` (default `~/.novafabric/capsules/`).
- Otherwise: validates `path` as an asset YAML spec (v0.1 behavior).

An existing path always wins, so an asset spec, a capsule directory and a replay
directory are all routed exactly as before.

```bash
nova validate ~/.novafabric/capsules/01HXAY7M5JZ8R7K4P9DPBYK2WX/
nova validate my-model.yaml
```

Tool-call schema conformance ([ADR-0128](./decisions.md); **experimental**) —
capsule directories only:

| Option | Default | Effect |
|---|---|---|
| `--schemas` | off | Also validate each tool call's `arguments`/`result` against its declared `arguments_schema_ref`/`result_schema_ref` JSON Schemas and print a conformance summary. Report-only: exit 0 even on violations. Records with no schema_ref are counted as `null` ("no schema declared" — not a failure); unresolvable refs are reported, never fatal. A non-blank `tool-calls.jsonl` line that is not a JSON object (truncated, corrupt, or a non-object value) is not a record: the report prints `N unparseable line(s), not checked` rather than omitting it. Report-only runs still exit `0`; under `--fail-on-schema-violation` such a line counts as a violation (exit `1`). Schema resolution is **local-only**: a relative ref resolves inside the capsule directory without following a link (no `..`, no FIFO, at most 1 MiB); an absolute ref resolves only inside NovaFabric's packaged `schemas/` directory, because this re-validates a capsule you may not have written (an absolute path anywhere is honoured at capture time only); `http(s)://` refs are never fetched. The same holds for every `$ref`/`$dynamicRef` *inside* a schema, at capture time and here: only refs within the schema document and the bundled JSON Schema meta-schemas resolve; a ref to any other URI (`http(s)://`, `file://`, or relative to a remote `$id`) is never retrieved, and that payload's verdict is `null` with a `schema-unresolved` error — never a crash, never a network request. A ref containing a NUL byte, or a schema file nested too deeply to parse, is likewise `schema-unresolved`; a tool-calls.jsonl line nested too deeply to parse is skipped like any other unparseable line (and kept byte-for-byte by `--write`). |
| `--fail-on-schema-violation` | off | With `--schemas`: exit non-zero if any checked payload violates its schema, or any non-blank `tool-calls.jsonl` line is not a parseable JSON object (CI gate: a record the gate cannot read never passes it). Without `--schemas` it (like `--write`) is refused with exit `2` instead of being silently ignored. |
| `--write` | off | With `--schemas`: persist the computed `schema_validation` verdict blocks back into `tool-calls.jsonl` (backfill capsules captured before this feature; `checked_at` records the backfill time). Only lines that gain a verdict change; every other line — including a truncated or non-object one — is kept byte-for-byte, and nothing is written when no record was annotated. Refused with exit `1` on a sealed capsule (its seal covers `tool-calls.jsonl`). Releases up to v0.107.0 deleted every line they could not parse and rewrote sealed capsules in place. |

```bash
nova validate --schemas ~/.novafabric/capsules/<run-id>/                            # report-only
nova validate --schemas --fail-on-schema-violation ~/.novafabric/capsules/<run-id>/ # CI gate
nova validate --schemas --write ~/.novafabric/capsules/<run-id>/                    # backfill verdicts
```

At capture time the same verdict is attached automatically whenever a tool-call record declares a
schema_ref — record-only, never raised into the workload. At replay time stored tool calls are
re-validated against their current schemas, under the same resolution rule as `--schemas` (an
absolute schema_ref outside the packaged schemas is `schema-unresolved`, never read): drift is recorded as `schema_drift` in
`replay_result.yaml` in every mode (each error message, which quotes the value, is a keyed digest unless the replay runs at capture level
`forensic` or `air_gapped`; then the message is kept, with the secret rules applied), and blocks eligibility (`exact_eligible: false`) in `exact`
mode only.

---

## Asset lifecycle commands — v0.12 additions (C-1.4, C-1.5)

### nova rollback \<name\> --actor \<id\>

Atomically roll back an asset to its most recent previous production version.

```bash
nova rollback my-agent --actor on-call-eng
nova rollback my-agent --to v1.8.0 --actor on-call-eng
```

Steps performed in one DB transaction:
1. Find the current `production` version (error if none). `nova promote` does not archive an
   earlier production version, so there can be several: the one that entered production last
   is the one rolled back.
2. Find the most recent prior `production` version (auto, or use `--to`).
3. Archive the current production version.
4. Promote the prior version back to `production`.
5. Write an audit log entry with a `rollback_reason` and a `gate` field.

**Gate (ADR-0312 D1).** "Prior production version" is read from the registry's append-only
status history (`asset_status_history`, which records every status change). A version that
history shows was in `production` is restored without a policy decision
(`gate: previously_production`) — archived or not. Any other `--to` target is a single-actor
move into production: it is refused (exit 1) unless the `promote_direct` policy action
explicitly allows it, exactly like `nova promote direct`, and it must also pass the lifecycle,
`promote` policy and eval gates (`gate: promote_direct`). Auto-discovery considers only
versions with production history; it never falls back to "some other version". A registry
created before the history table records its current production versions when first opened
by this release; versions archived before that have no history and take the gated path.

History is evidence only for the registration it was written for. Each history row
records the asset's row id and the SHA-256 of its stored spec, and counts only if both
match the version as it is registered now. A row re-created under the same name@version
(by a restore, a migration or a direct database write), even with identical content, has
no production history of its own and takes the gated path. History rows written before
these columns existed count only if they are no older than the current registration.

Options:
- `--to <version>` — target an explicit rollback version instead of auto-discovery.
- `--actor <id>` — recorded in the audit log and as `promoted_by` (default: `cli-user`).
- `--db <path>` — registry DB to use (default: `NOVAFABRIC_DB_PATH`, else `$NOVAFABRIC_HOME/registry.db`).

Errors (exit 1) when there is no current production version, no prior production version in
the history, or a `--to` target without production history lacks a `promote_direct` allow.

### nova unregister \<name@version\>

Hard-delete an asset version from the registry. Removes the asset record, its eval
results, and approvals. Blocked for `staging`, `production`, and `pending_approval`
assets unless `--force` is given. The `UNREGISTER` audit entry is written before the delete is
committed: if it cannot be written, the command fails and nothing is deleted.

```bash
nova unregister fraud-model@1.0.0
nova unregister fraud-model@1.0.0 --yes          # skip confirmation
nova unregister broken-agent@dev --force          # override status guard
nova unregister old-model@v2 --actor ops-eng --db ./registry.db
```

Options:
- `--actor <id>` — identity recorded in the audit trail (default: OS username).
- `--force` — override the status guard; permits deletion of `staging`/`production` assets.
- `--yes, -y` — skip interactive confirmation (for CI/scripts).
- `--db <path>` — override registry DB path (`NOVAFABRIC_DB_PATH` env var also accepted).

| Status at deletion | Default | With `--force` |
|---|---|---|
| `development`, `validated`, `archived` | ✅ allowed | ✅ allowed |
| `staging`, `production`, `pending_approval` | ❌ blocked | ✅ allowed |

> **Note:** Consumed and `depends_on` lineage edges referencing the deleted asset are
> preserved — they record what actually happened in captured runs. Only the synthetic
> `reg:<name>@<version>` dependency edges (written at registration time) are removed.

### nova capture ... --asset \<ref\> --require-asset-status \<statuses\>

Gate a capture run on the named asset's lifecycle status.

```bash
nova capture --asset my-agent@v1 --require-asset-status staging,production -- python agent.py
nova capture --asset my-agent@v1 --warn-if-asset-status development -- python agent.py
nova capture --asset my-agent@v1 --require-asset-status production --require-registered -- python agent.py
```

Options:
- `--asset <ref>` — asset to check (e.g. `my-agent@v1` or `my-agent`).
- `--require-asset-status <statuses>` — comma-separated statuses; exits non-zero before spawning the subprocess if the asset's status is not in the allowed set. Nothing is written to disk.
- `--warn-if-asset-status <statuses>` — emits a structured warning but does not block.
- `--require-registered` — blocks if the named asset is absent from the registry (default: warn only).

`--require-asset-status` and `--require-registered` need `--asset`. Without it, or with an empty
status list, the command exits `2` and runs nothing.

---

## Storage and server commands (v0.7)

> **Two optional server-mode components ship in v0.7 — they are independent:**
>
> | Command | Package extra | Purpose | Auth |
> |---|---|---|---|
> | `nova serve --experimental` | `novafabric[serve]` | **Local dashboard** — browse capsules, registry, and lineage in a browser. Single-user, loopback-only. **Not read-only** — it also exposes mutating and irreversible operations behind the session token. | Single-use token |
> | `nova server start` | `novafabric[server]` | **Multi-user REST API** — Postgres/SQLite backend, OIDC + RBAC, offline tokens. For teams and CI pipelines. | OIDC Bearer / offline JWT |
>
> Local CLI commands (`nova capture`, `nova validate`, `nova replay`, etc.) require **neither** extra and work without any server.

Requires: `pip install 'novafabric[server]'`

### nova doctor --recover

Redact the files of a capture that was killed before it finished. Such a capsule has no
`capsule.yaml`, and its files are exactly as the workload wrote them, secrets included.
`nova capture` prints a warning that names the run; it changes nothing itself.

```bash
nova doctor --recover
nova doctor --recover --capsules ./capsules
nova doctor --recover --legacy
```

- Every file is scanned with the built-in secret rules a finished capture uses. A file is replaced only by
  a redacted copy already written to disk; if anything fails the raw files stay, the failure
  is printed and the exit code is **1**. As at capture, a binary file that holds a secret is
  dropped.
- No masker is run. A capture that had maskers (`--masker`, `--masking-config`,
  `.novafabric/masking.yaml`) or `--pii-subject` leaves a `.<run_id>.capture.masked` file
  beside its capsule until it finishes; for such a run recovery **withholds** every file the
  maskers read instead of keeping it on the built-in rules alone, and says how many. Keep
  that file with the capsule: a capsule moved to another store without it is only redacted.
  Recovery also withholds when the directory it is run from has maskers in
  `.novafabric/masking.yaml`, or a masking config there that cannot be read: this covers a
  run that left no such file.
- A run that is still alive is skipped (`running`): `nova capture` and its workload hold a
  lock beside the capsule, and recovery holds it while it works. A run is also `running`
  while any process is left in its workload's process group, such as a child that did not
  inherit the lock. A child that starts its own session (`setsid`) is not seen.
- `detached` (the workload ran in a container, pod or batch job, which cannot hold the lock,
  or the run started on another host, whose lock may not be visible here) and `no-lock` (an
  older version started the run) are skipped too.
- Pass `--legacy` once you know nothing is still writing. It overrides `detached`,
  `no-lock` and the process group check (a group id can be reused), never a held lock.
- `finished` means the run completed while the command was looking; nothing was changed.
- A recovered capsule stays incomplete and unsealed. `recovered.json` records when and why,
  and `redaction-proof.json` what was masked.
- POSIX only: on Windows there is no lock, so a capsule is recovered only with `--legacy`.

`--capsules` names the capsule store (default: the configured capsule directory).

### nova doctor [--check-extras] [--check-storage] [--check-scheduler] [--check-tokens] [--check-server] [--check-cves]

Run diagnostic checks on the NovaFabric installation.

```bash
nova doctor --check-extras
nova doctor --check-storage
nova doctor --check-storage --backend postgres
nova doctor --check-storage --backend postgres --postgres-dsn "postgresql://..."
nova doctor --check-storage --db-path /path/to/custom.db
nova doctor --check-scheduler
nova doctor --check-tokens
nova doctor --check-server
nova doctor --check-server --server-config /etc/novafabric/server.yaml
nova doctor --check-cves --advisory-snapshot osv-snapshot.json
```

With `--check-tokens`: reports how many serve-token records still store the secret itself
rather than only a fingerprint. ADR-0252 stopped writing the secret, but could not rewrite
records already on disk, so an upgraded install can be correct for new tokens and still hold
old ones in the clear.

**This one report also prints during any `nova doctor` run that has a `--check-*` flag**, not only with `--check-tokens` — an
operator who does not already know such records exist is exactly the operator who will not
think to ask about them. Only the explicit `--check-tokens` makes it affect the exit code
(**1** when any are found, or when the token store cannot be read), so no existing invocation
changes its result. An unreadable store is reported as `cannot read token store: <reason>`,
never as OK. The report counts
the affected records and never prints a secret.

With `--check-extras`: lists every optional extra as complete or incomplete, names the
distributions missing from each, and prints the exact command that installs one:
`pip install 'novafabric[<extra>]'`, or `uv tool install …` / `pipx inject …` for a
[tool install](getting-started.md#adding-an-extra-later). This answers "which extra do I need?"
without reading `pyproject.toml`.

The extra names and their requirements are read from the installed distribution metadata,
so the report cannot drift from what the package actually declares. Presence is checked per
*distribution*, not by importing — a distribution name is not reliably its import name
(`python-louvain` imports as `community`), and a diagnostic should not execute third-party
imports just to look.

**Exit code stays 0.** Most installs deliberately omit most extras, so an incomplete extra
is information, not failure.

```console
$ nova doctor --check-extras

Optional extras
✓   query              duckdb
✗   serve              missing: fastapi, uvicorn

  1 of 31 extras incomplete. Features that depend on them will fail at import.
  Install one with:
    pip install 'novafabric[serve]'
  Developing on the repo? `uv sync --all-extras` installs every one.
```

Without any flag, prints a hint and exits 0. With `--check-storage`:

- Reports the active backend (`sqlite` or `postgres`).
- Shows the Alembic schema version and migration status.
- Prints per-table row counts.
- Is read-only: it creates no directory, database file or `-wal`/`-shm` sidecar, and does
  not switch the file's journal mode. An existing SQLite file is opened through a read-only
  URI (the same one `--check-server` uses); a missing one is reported as
  "does not exist — would be created on first use" and left uncreated.
- A Postgres connection error names the target as `host/dbname`. The DSN and the password
  are never printed. When libpq's DSN-parse error quotes the DSN, its text is dropped. Any
  other error keeps libpq's text with the DSN and the password replaced by `***`, so it
  can still name the role (`password authentication failed for user "…"`) and the
  server address.
- Reports only a missing table as absent. An existing database that cannot be read (locked,
  I/O error, a `-shm` sidecar you may not open) is an error, never "not initialised".
- On Postgres, only a missing table is reported as absent. Any other read failure (a role
  without `SELECT`, a dropped connection) is an error, reported the same way as a
  connection error, never as "not initialised".
- Exits 0 on success, 1 on error.

With `--check-scheduler` (**works today**, OQ-06 / PAR-ADR-003 condition 2): detects a
mismatch between a scheduler's own native env vars (e.g. Slurm's `SLURM_JOB_ID`, set by
the scheduler daemon itself) and the `NOVAFABRIC_*` env-var contract (FR-18) a submission
wrapper should have propagated into the job. This surfaces, on demand, the case FR-20's
runtime fallback otherwise handles silently: capture still defaults to
`capsule_role=STANDALONE` with a synthesised `global_run_id` so the workload is never
blocked, but that quietly loses parent/child linkage for the run. For Slurm specifically,
also reads `SLURM_EXPORT_ENV` to distinguish a site `--export=NONE`/`NIL` policy (env
export disabled at the cluster level) from a submission-script gap (the wrapper simply
never set `NOVAFABRIC_GLOBAL_RUN_ID`). Exits 0 if no scheduler is detected or the contract
vars are present; exits 1 with a diagnosis + remediation hint otherwise.

Options:
- `--check-storage` — enable storage health report (ADR-0016)
- `--check-scheduler` — enable the scheduler/env-var contract check (OQ-06)
- `--backend TEXT` — `sqlite` (default) or `postgres`
- `--db-path PATH` — override the SQLite path; defaults to `NOVAFABRIC_DB_PATH`
- `--postgres-dsn TEXT` — Postgres DSN; defaults to `NOVAFABRIC_POSTGRES_DSN`
- `--check-server` — read-only preflight for a `nova server start` deployment (see below)
- `--server-config PATH` — server YAML for `--check-server`; defaults to
  `~/.config/novafabric/server.yaml`, the file `nova server start` reads
- `--check-cves` — known advisories for the installed packages, from an offline snapshot
  (see below)
- `--advisory-snapshot PATH` — the snapshot `--check-cves` reads; defaults to
  `NOVAFABRIC_ADVISORY_SNAPSHOT`. Given without `--check-cves`, it is a usage error (exit 2)

#### `--check-cves`: known advisories, offline (**experimental**, ADR-0249 D4)

Compares the packages installed in this Python environment with an *advisory snapshot*: a
JSON file listing, for each pinned package of a closure, the OSV.dev advisories known when
the snapshot was built. It never goes online. Without a snapshot it fails (exit 1) and says
where to get one; it does not fall back to a network lookup.

Every report starts with the snapshot's source and date and its age in days:
**advisories published after that date are not shown.** To learn about newer ones, get a
newer snapshot.

- **FAIL** (exit 1): an installed package, at the exact version the snapshot recorded, has
  advisories. Each one is listed with its id, severity (`UNKNOWN` when OSV gave none) and
  the versions OSV lists as fixed (from its version ranges; commit ranges are left out). One issue can appear twice, as a `GHSA-` and a `PYSEC-`
  record that alias each other: they can carry different severities, so both are shown.
- **WARN** (exit 0): installed packages the snapshot does not cover, at all or at this
  version, are counted and the first ten named. They were not checked. Build the snapshot
  from the same pins you install, so that only packages installed outside the closure
  (such as `pip` itself) are left uncovered.
- **PASS** (exit 0): no covered package has an advisory. If the snapshot covers *none* of
  the installed packages, nothing was checked, and that is a **FAIL** (exit 1).
- A snapshot that cannot be read (missing, over 64 MiB, not JSON, nested too deeply, or not
  a valid snapshot) is a **FAIL** (exit 1) that names the problem, never a traceback.

Where a snapshot comes from:

- `scripts/build_advisory_snapshot.py --requirements requirements.txt --out
  osv-snapshot.json`, on a connected machine, from a hashed requirements file (an air-gap
  bundle's `requirements.txt`, or `uv export --no-emit-project`). It queries OSV.dev for each
  exact pin (a wildcard or range is refused) and
  fails without writing anything if any request fails, so a snapshot is never partial.
  `--osv-url` points it at another OSV-compatible API.
- `scripts/build_airgap_bundle.py --advisory-snapshot FILE` (**experimental**) bundles it as
  the signed member `advisories/osv-snapshot.json`, refusing one that does not record every
  pin of the closure; the bundle's `INSTALL.txt` ends with the command to run.

A snapshot is plain JSON and is not signed on its own; inside a verified bundle it is signed
with the rest. Moved on its own, it needs the same care as any other input. Names are compared PEP 503-normalized; versions as written, because
the snapshot is built from the same pins that are installed.

#### `--check-server`: server deployment preflight (**experimental**)

Run it on the host, as the service user, before `nova server start`. It reads the same
configuration the server reads (the YAML file through the server's own loader, plus the
`NOVAFABRIC_SERVER_*` / `NOVAFABRIC_*` environment) and prints one line per check:
**PASS**, **FAIL**, **WARN** or **SKIP**, with a one-line `fix:` under anything that needs one.
`--backend`, `--db-path` and `--postgres-dsn` apply to `--check-storage` only; `--host`,
`--port` and `--backend` passed to `nova server start` are not seen, so put them in the file
or the environment to have them checked.

| Check | What it verifies | FAIL when |
|---|---|---|
| `server-extra` | `fastapi` and `uvicorn` are installed (looked up, not imported) | either is missing |
| `config` | the YAML parses and validates with the server's loader, env overrides included | invalid, unreadable, or a `--server-config` file that does not exist (`nova server start --config` refuses the same file) |
| `data-dir`, `capsule-dir` | `$NOVAFABRIC_HOME` and the capsule store exist, are writable by you and are not world-writable | world-writable, not writable, or cannot be created (absent but creatable is WARN) |
| `capsule-store` | no capsules sit in another store of the deployment that the server will not serve: `$NOVAFABRIC_HOME/capsules` and, when `NOVAFABRIC_HOME` is set, `$NOVAFABRIC_HOME/../capsules` (the dashboard mode's `/data/capsules` in the image and the chart). Reads at most 256 entries of each, moves nothing | never (a store holding capsules is WARN, naming both paths and the `NOVAFABRIC_CAPSULE_DIR` value to set; `nova server start` logs the same warning) |
| `secret-files` | `.server-token`, the evidence signing key and the `NOVAFABRIC_OFFLINE_KEY_PATH` private key have no group/world permission bits | any of them does, or the offline key path names no file |
| `database` | sqlite: the registry file's migration stamp; postgres: the DSN is reachable and the registry track is at head | the server would refuse to start (schema behind, ahead/foreign, or an empty Postgres), or Postgres is unreachable within 2 s |
| `listen-port` | nothing accepts connections on the configured address | something does (a privileged port as non-root is WARN) |
| `tls` | when `tls.enabled`: both files exist and are readable, the key is owner-only, the certificate is PEM and inside its validity window | any of those fails (expiry within 30 days is WARN; TLS off on a non-loopback host is WARN) |
| `auth-token` | without OIDC: the pinned `NOVAFABRIC_SERVER_TOKEN` or the `.server-token` file | the token file is empty (the server writes a new token into it at the next start, so any copy of the old token stops working) |
| `audit-log` | the hash-chained audit log is, or can be created, writable | it cannot be written |
| `seal-key` | when NovaSeal is configured: the profile parses, the certificate is readable, a `local` key is readable and owner-only | any of those fails (not configured is SKIP; a KMS profile is not contacted) |

The server enforces **no minimum length** on a pinned token. `auth-token` WARNs (it does not
fail) when a token is shorter than the 43 characters of the token the server generates
itself; the token is measured, never printed. The `database` check reports exactly the states
the server's own start-up schema guard refuses on as FAIL, and the states it starts on with a
warning as WARN; `NOVAFABRIC_ALLOW_SCHEMA_SKEW=1` turns those FAILs into WARNs, as it does for
the server.

**Read-only.** `--check-server` creates, changes and deletes nothing: no directory, no token,
no schema stamp. The SQLite registry is read without creating its `-wal` / `-shm` files, and
at the exact `db_path` the server opens (a leading `~` is not expanded by the server, so
preflight WARNs about it). A config file that fails to parse is reported by error type and
line/column only, never quoted, because the broken line may hold a secret. It never binds a socket: the port check makes one TCP connect to the
configured address (loopback for `0.0.0.0` / `::`) and does not resolve host names (a host
name is SKIP). It contacts no external service. The only connection off the host is the one
you configured: with the `postgres` backend, at most two short connections to
`NOVAFABRIC_POSTGRES_DSN` (2 s connect timeout) that run `SELECT` only. A DSN is never echoed.

Limits: the port check sees a listener on the probed address only, not one bound to a different
interface of the same host; it does not check that the TLS key matches the certificate.

Exit code: **1** if any check FAILs, otherwise **0** (WARN and SKIP do not fail). There is no
`--json` output yet.

```console
$ nova doctor --check-server --server-config /etc/novafabric/server.yaml

Server deployment preflight (read-only)
PASS  server-extra  fastapi and uvicorn are installed
PASS  config        /etc/novafabric/server.yaml parses and validates
PASS  data-dir      /srv/novafabric exists and is writable (mode 0o700)
WARN  capsule-dir   /srv/novafabric/capsules does not exist yet; it is created on first use
                    fix: mkdir -p -m 700 /srv/novafabric/capsules
FAIL  secret-files  group/world-accessible: server token /srv/novafabric/.server-token (mode 0o644)
                    fix: chmod 600 /srv/novafabric/.server-token
PASS  database      postgres: registry track at head (db=… head=…)
PASS  listen-port   127.0.0.1:7433 is free
SKIP  tls           tls.enabled is false (loopback listener)
PASS  auth-token    token from /srv/novafabric/.server-token is 43 characters
PASS  audit-log     /var/log/novafabric/audit.jsonl (NOVAFABRIC_AUDIT_LOG_PATH) is writable
SKIP  seal-key      NovaSeal not configured (no NOVAFABRIC_SEAL_CONFIG, no novaseal.yaml in NOVAFABRIC_HOME)

  7 pass, 1 warn, 1 fail, 2 skip
```

---

### `nova ingest-capsule`

Populate the `runs_cache` index from capsule files on disk. Does not require
`nova serve` to be running. Requires Scale-S1 (`runs_cache` table) which ships
with `nova serve`.

```
nova ingest-capsule [RUN_ID] [OPTIONS]
```

One `run_id` has one index row. A capsule whose `capsule.yaml` claims a `run_id`
that another capsule on disk holds is refused (exit 1; `409` from
`POST /api/ingest-capsule`), unless its directory is named after that `run_id`
and the holder's is not (works today).

**Arguments:**
- `RUN_ID` — Run ID to ingest (required unless `--all` or `--watch`)

**Options:**

| Flag | Default | Description |
|---|---|---|
| `--all` | off | Re-index all capsules in `capsule-dir` |
| `--watch` | off | Foreground watcher loop (Ctrl+C to stop) |
| `--interval FLOAT` | `$NOVA_WATCHER_INTERVAL`, else 2.0 | Poll interval in seconds (`--watch` only). Must be a finite number > 0. |
| `--backend TEXT` | `$NOVA_WATCHER_BACKEND`, else auto | `auto` \| `polling` \| `watchdog`. Any other value is refused (exit 2). |
| `--capsule-dir PATH` | `$NOVAFABRIC_CAPSULE_DIR` | Override capsule directory |
| `--db-path PATH` | `$NOVAFABRIC_DB_PATH` | Override registry DB path |

**Environment variables:**

| Variable | Default | Effect |
|---|---|---|
| `NOVA_WATCHER_BACKEND` | `auto` | Backend when `--backend` is not given (also used by `nova serve`) |
| `NOVA_WATCHER_INTERVAL` | `2.0` | Poll interval when `--interval` is not given (also used by `nova serve`) |

Precedence is **explicit flag, then environment, then default**. An unknown backend or an
unusable interval (non-numeric, `0`, negative, `nan`, `inf`) is refused with exit code 2 and a
message naming the flag or variable it came from; `nova serve` refuses to start on a bad
`NOVA_WATCHER_*` value instead of binding its port. The `--watch` banner prints the effective
backend and interval. Up to v0.106.0 an unknown backend silently became `auto`, and the
environment overrode an explicit flag while the banner printed the flag value.

**Exit codes:** `0` indexed (or `--all` / `--watch` with nothing to index); `1` the capsule
for `RUN_ID` was not found, or no `RUN_ID`, `--all` or `--watch` was given; `2` a bad
`--backend` / `--interval`. When the capsule directory does not exist the command warns:
`--all` exits 0, `--watch` keeps waiting, and a single `RUN_ID` is still resolved (an absolute
capsule path is ingested; a bare id exits 1).
The `watchdog` backend sees a capsule directory when it is created, which is when a capture
starts; `capsule.yaml` is written only when it finishes. Such a directory is checked again on
every poll until its manifest appears, and so is a capture already running when the watcher
starts (at most 4096 at once; past that the watcher falls back to a rescan, and when room
frees up it picks up again every directory still waiting for its manifest). Earlier, that
run was left out of the index until a restart or `nova ingest-capsule --all`.

**Examples:**
```bash
# Index a specific run
nova ingest-capsule abc123

# Full re-index after moving capsules from another machine
nova ingest-capsule --all

# Foreground watcher — prints each new capsule as it appears
nova ingest-capsule --watch --interval 5

# Use inotify/FSEvents backend (requires pip install novafabric[watch])
nova ingest-capsule --watch --backend watchdog
```

**Works today.** Requires `novafabric` ≥ v0.36.0.

---

### nova migrate-to-postgres

One-time idempotent migration from a local SQLite registry to Postgres. Per [ADR-0016](./decisions.md).

```bash
# Dry run — see what would be migrated without writing
nova migrate-to-postgres --dry-run

# Full migration
nova migrate-to-postgres \
  --source ~/.novafabric/registry.db \
  --target "postgresql://user:pass@host/db"

# With a JSONL migration log
nova migrate-to-postgres --target "$NOVA_DSN" --log migration.jsonl
```

Options:
- `--source PATH` — source SQLite database (default: the registry every other command uses — `$NOVAFABRIC_DB_PATH`, else `$NOVAFABRIC_HOME/registry.db`, resolved when the command runs). It is opened read-only whatever its path holds; a `#`, `?` or `%` in a directory name used to make the command read an empty database elsewhere and report success with zero rows
- `--target TEXT` — Postgres DSN; can also be set via `NOVAFABRIC_POSTGRES_DSN`
- `--dry-run` — list capsules that would be migrated without writing
- `--log PATH` — optional JSONL log file (one record per table)

It migrates five tables: `assets`, `eval_results`, `lineage_nodes`, `lineage_edges` and
`asset_status_history`. Any other source table that holds rows — label protections,
maker-checker approvals and proposals, label history, comments — has no Postgres
counterpart here, so the run names it (`✗ Tables not migrated: …`) and exits `1`, in
`--dry-run` too; only the derived `runs_cache` and schema bookkeeping are skipped by design.
Releases up to v0.107.0 dropped those rows and reported success.

Exit codes: `0` = success (row counts verified, every source row found in Postgres under
its primary key, nothing left behind), `1` = verification failure or a table left behind,
`2` = connection error.

The SQLite file is never modified or deleted. Upsert semantics prevent
duplicates on re-run after a partial failure. A source row the insert skips because it
collides with a *different* Postgres row on a unique key — an asset with the same name
and version under another id, a lineage node with the same kind and ref — is not in
Postgres; the run names the table (`FAIL — source rows not in Postgres: …`) and exits
`1`, even when the target's own rows keep its count at or above the source's. A row
whose primary key is already in Postgres counts as migrated and is not compared field
by field: a re-run does not update a row that changed in SQLite since the first run.

---

### nova migrate \<source\> -o \<output\>

**works today** ([ADR-0034](./decisions.md) §6). Converts one capsule directory from the
`schema_version: 0.1.0` draft (what every writer stamps today) to the `1.0.0` format. It copies
`<source>` to `--output`, bumps every `schema_version: 0.1.0` field in `capsule.yaml`,
`replay.yaml`, `env.lock`, `manifest.json`, `redaction-proof.json` and the `*.jsonl` streams, and
appends a `migration_source` lineage edge (same run id, source identified by the SHA-256 of its
`capsule.yaml`, never by path) to the copy's `lineage.jsonl`. The source is never modified.

A NovaSeal seal does not carry over: for a sealed source the command still exits 0 but prints a
warning, because `nova verify` on the copy reports the rewritten files as modified. Keep the
source as the sealed record.

```bash
nova migrate path/to/old-capsule/ -o path/to/new-capsule/
nova migrate path/to/old-capsule/ -o path/to/new-capsule/ --json-errors
```

Options:
- `<source>` (positional, required) — source capsule directory (`schema_version: 0.1.0`)
- `--output, -o PATH` (required) — destination for the migrated copy; must not already exist and must be outside `<source>`
- `--json-errors` — emit a structured JSON error (`error`, `field`, `rule`, `spec_section`) to stderr instead of the human-readable message

Exit codes: `0` (migrated), `1` (source missing, not a directory, no `capsule.yaml`, already at
`1.0.0`, any other source version, a capsule file that is malformed or not a mapping, output exists or is
inside the source, or the source holds a symbolic link — nothing
is written). Unlike `nova migrate-schema` (below), which upgrades many capsules in place, this
writes one new copy.

### nova migrate-schema

Batch-migrates capsule directories from schema v0 to v1.0.0. Walks every capsule sub-directory under `--capsule-dir`, inspects the manifest, and applies any needed upgrades. Safe to re-run — already-migrated capsules are skipped, except that a leftover `event_log.jsonl` is still renamed (never over an existing `model-calls.jsonl`, and not in a sealed capsule). A sealed capsule is never changed in place: one that needs migrating is reported as failed (a dry run lists it as skipped); for a capsule with a `capsule.yaml`, `nova migrate` writes a migrated copy instead.

```bash
# Preview changes without writing (recommended first pass)
nova migrate-schema --capsule-dir ~/.novafabric/capsules --dry-run

# Migrate in-place
nova migrate-schema --capsule-dir /data/nova/capsules

# Migrate with .v0.bak rollback copies
nova migrate-schema --capsule-dir /data/nova/capsules --backup
```

What the migration does for each capsule whose `manifest.json` is below v1:

1. Sets `schema_version` → `"1.0.0"`
2. Renames `event_log.jsonl` → `model-calls.jsonl` (legacy v0 file name)
3. Adds `format_version: "1"` to the metadata block when absent

Options:
- `--capsule-dir PATH` — root directory containing one sub-directory per capsule (default: where `nova capture` writes — `$NOVAFABRIC_CAPSULE_DIR`, else `$NOVAFABRIC_HOME/capsules/`, resolved when the command runs)
- `--dry-run` — preview what would change; no files are written
- `--backup` — copy original files to `<file>.v0.bak` before overwriting; allows manual rollback

Exit codes: `0` = all capsules migrated or already at v1, `1` = one or more capsule migrations failed.

Implemented in `src/novafabric/cli/migrate_schema.py` (G-F track, v0.29.0).

---

### nova migrate-format (experimental, ADR-0165 NF-332)

**Experimental.** Records a *format-migration hop* in a capsule's preservation facet
(`facets.preservation.format_migration_chain`) and walks the chain offline back to the
facet's `original_root`. Each hop carries `from_version`, `to_version`, `migrated_at`,
`tool_ref` (a `sha256:` digest or URI of the migrator — never the migrator itself),
`pre_digest`, `post_digest`, and `parent` (the prior hop's `post_digest`, `null` for the
first). `parent` and `pre_digest` are derived from the chain, never typed in.

**Record-only.** It does not run the migrator and **never modifies a stored capsule** —
rewriting `capsule.yaml` would change the bytes its seal covers. The updated facet is
written as JSON to stdout or to a new `--output` file (an existing file is never
overwritten). Unlike `nova migrate` / `nova migrate-schema`, which rewrite a capsule to the
current schema, this command only records that a migration happened elsewhere.

```bash
# Record the first hop; from_version defaults to run-capsule@<schema_version>
nova migrate-format --capsule 01HX... --to run-capsule@0.3.0 \
  --tool sha256:<migrator-digest> --migrated-artifact migrated/capsule.yaml \
  -o preservation.json

# Extend a standalone facet document by one more hop
nova migrate-format --facet preservation.json --to run-capsule@0.4.0 \
  --tool https://tools.example.org/migrators/0.3-to-0.4 --post-digest sha256:<hex> \
  -o preservation-v2.json

# Only verify the existing chain (offline); JSON verdict on stdout
nova migrate-format --facet preservation-v2.json --check --json
```

The walk reports `chain_walk_ok` (no broken/missing `parent`), `reaches_original_root`,
`acyclic`, and `monotonic` (each hop moves the version strictly forward within one format
family, hops are contiguous, time never runs backwards). A hop is refused if the existing
chain is already broken or if the new hop would break it. Each accepted hop also appends a
PREMIS `migration` event to `provenance_events`.

Options: `--capsule REF` or `--facet PATH` (exactly one) · `--to VERSION` · `--tool REF` ·
`--post-digest DIGEST` or `--migrated-artifact PATH` (exactly one; the file is hashed, not
copied) · `--from VERSION` · `--migrated-at RFC3339` (default: now, UTC) ·
`--output/-o PATH` · `--check` · `--json`.

Exit codes: `0` = hop recorded / chain ok, `1` = chain broken or hop refused (including a
stored `format_migration_chain` that is malformed or tampered; with `--check --json` the
verdict is `{"ok": false, "malformed_record": "..."}`), `2` = bad input (flags, an
unreadable or unparseable file, no anchor). Every run prints the in-mission-boundary line on stderr: NovaFabric records
format-migration provenance only and makes no claim that a migration was faithful,
authorized, or regulator-accepted.

**Not yet implemented (future design, ADR-0165 P3–P5):** `nova preserve`, `nova fixity`,
`nova export-preservation`, and sealing the updated facet into an Evidence Bundle. (The
record-only half of P3 shipped as `nova preservation` — below.) Implemented in
`src/novafabric/cli/migrate_format.py` and `src/novafabric/preservation/format_migration.py`.

---

### nova preservation (experimental, ADR-0165 NF-333/334)

**Experimental, record-only.** Records and verifies two evidence-longevity histories inside
a capsule's preservation facet (`facets.preservation`):

- **`crypto_migration`** (NF-333) — re-seal events `{from_alg, to_alg, resealed_at,
  upgrade_ref, original_sig_preserved: true, renewal_timestamp_ref}`. `upgrade_ref` is an
  opaque reference to the NF-192 `upgrade-signature` operation that did the signing.
  `original_sig_preserved` is a **required literal `true`**: a re-seal that dropped or
  overwrote the original signature is a replacement, not a migration, and is refused.
- **`ltv_renewal_chain`** (NF-334, RFC 4998 semantics) — archive-timestamp renewals
  `{renewal_type, covered_digest, new_timestamp_ref, new_hash_alg, renewed_before, parent,
  renewed_at?, timestamp_expires_at?}`. `parent` (the previous renewal's
  `new_timestamp_ref`) is derived, never typed in.

It **generates no key, calls no Timestamp Authority, and performs no signature** (there is
no ML-DSA code in NovaFabric); the operations are recorded by reference. `--capsule` is
read-only — the updated facet is written as JSON to stdout or to a new `--output` file
(an existing file is never overwritten).

`reseal record --resealed-at` and `ltv append --renewed-at` take an RFC 3339 time (default: now,
UTC); `reseal record --agent REF` names the PREMIS agent (digest or URI) recorded in the
provenance event.

```bash
# Record a re-seal (the original-signature assertion is mandatory)
nova preservation reseal record --facet preservation.json \
  --from-alg ed25519 --to-alg ml-dsa-65 \
  --upgrade-ref NF-192:upgrade-signature#op-1 \
  --renewal-timestamp-ref sha256:<tst-digest> --original-sig-preserved -o v2.json
nova preservation reseal verify --facet v2.json --json

# Append an LTV renewal; covered_digest defaults to the previous token for a timestamp_renewal
nova preservation ltv append --capsule 01HX... --type timestamp_renewal \
  --covered-digest sha256:<evidence+tst> --new-timestamp-ref sha256:<tst-2029> \
  --new-hash-alg sha256 --renewed-before 2030-01-01 --expires-at 2035-01-01 -o v3.json
nova preservation ltv verify --facet v3.json --json
```

`ltv verify` reports `covers_previous` (each renewal's `parent` is the previous token; a
`timestamp_renewal` covers exactly that token; a `hash_tree_renewal` covers a fresh state
under its own hash), `hash_algs_ok` (no downgrade in the explicit order sha224/sha3-224 <
sha256/sha3-256 < sha384/sha3-384 < sha512/sha3-512; an unknown algorithm such as sha1 is a
finding; a `timestamp_renewal` may not change the hash), and `renewed_in_time`
(`renewed_before` never moves backwards and is no later than the previous timestamp's
recorded expiry). `reseal verify` checks the original-signature assertion, algorithm
continuity, no post-quantum→classic downgrade, no step down in signature strength
(`signature_alg_downgrade` — ranked PQC above classic, then by NIST PQC security category
for ML-DSA/SLH-DSA and by classical security bits per NIST SP 800-57 for RSA/ECDSA/EdDSA,
e.g. `ml-dsa-87 → ml-dsa-44` or `ed25519 → rsa-pkcs1-2048`), known algorithm identifiers, monotonic time,
and a fresh renewal timestamp per re-seal. `record`/`append` refuse to extend a record that
already fails, or to add an entry that would break it; each accepted entry also appends a
provenance event.

Exit codes: `0` = recorded / ok, `1` = record broken or refused (including
`--original-sig-dropped`, and a stored `crypto_migration` / `ltv_renewal_chain` that is
malformed or tampered — with `verify --json` the verdict is `{"ok": false,
"malformed_record": "..."}`), `2` = bad input (flags, an unreadable or unparseable file,
no anchor). Every run prints the in-mission-boundary line
on stderr. **Not verified offline:** timestamp tokens are not dereferenced and hash-tree
digests are not recomputed — that is the NF-339 re-verification receipt (future design).
Implemented in `src/novafabric/cli/preservation.py` and
`src/novafabric/preservation/reseal.py`.

---

### nova settlement (experimental, ADR-0163 NF-315)

**Experimental, record-only.** `nova settlement chain` walks the agent-to-agent payment
provenance chain stored in a capsule's settlement facet (`facets.settlement.a2a_payment_chain`)
offline. Each hop is `{hop_index, payer_agent_ref, payee_agent_ref, amount: {amount_minor,
currency}, settlement_ref, parent_hop}` — amounts are integer minor units (never a float),
`settlement_ref` is a `sha256:` digest, and `parent_hop` is `null` on the first hop and must
name an **earlier** hop otherwise. NovaFabric **moves no value**, holds no funds, contacts no
payment network, and decides no dispute; `moved_value: false` is on every verdict.

```bash
nova settlement chain --capsule 01HX...                 # read-only
nova settlement chain --facet settlement.json --depth 3 --json
```

The walk (one linear pass, at most 1024 hops) reports `ordered` (`hop_index` equals the
recorded position, no duplicates), `no_broken_parent` (first hop has no parent; every other
hop's parent resolves to an earlier hop), `acyclic` (no parent points at itself or a later
hop), `linear` (no hop is the parent of two hops — the chain does not fork), `continuous`
(each payer is its parent hop's payee) and `currency_consistent` (no FX between hops — a
rate would have to be chosen, which is adjudication). `--depth N` limits the hops *shown*
(newest first, following `parent_hop` back); the verdict always covers the whole chain. A
card number, IBAN or credential anywhere in the facet is refused and never echoed.

Exit codes: `0` = the walk passed, `1` = the evidence is broken or absent (a failing walk,
no settlement facet or no chain, a malformed or secret-bearing facet — fail-closed), `2` =
bad input (flags, an unreadable, oversized or unparseable file, no such capsule). Every run
prints the in-mission-boundary line on stderr. The negotiated-agreement (NF-316) and
invoice/receipt (NF-319) records ship as library APIs only (`novafabric.settlement`);
`nova settlement bind|show|verify|reconcile|finality|reversals`, `nova dispute` and
`nova export-settlement` remain **planned**. Implemented in
`src/novafabric/cli/settlement.py` and `src/novafabric/settlement/chain.py`.

---

### nova db (Phase 5 — MetadataStore management)

MetadataStore management commands (ADR-0040, FR-05, FR-06). Requires `novafabric[server]` for Postgres operations.

#### nova db migrate-to-postgres

Idempotent migration of MetadataStore tables (runs, capsules, signatures, retention_policies) from a local SQLite metadata database to Postgres.

```bash
nova db migrate-to-postgres \
  --source ~/.novafabric/metadata.db \
  --target "postgresql://nova:pass@host:5432/novafabric"

# With batch size and JSON report
nova db migrate-to-postgres \
  --source ~/.novafabric/metadata.db \
  --target "$NOVA_META_DSN" \
  --batch-size 500 \
  --report /tmp/migration-report.json
```

Options:
- `--source PATH` — source SQLite metadata.db (**required**)
- `--target TEXT` — Postgres DSN (**required**)
- `--batch-size INT` — rows per INSERT batch (default: 1000, at least 1; a smaller value exits 2)
- `--report PATH` — write a JSON migration report to this path

`written` counts the rows this run inserted; rows already in Postgres are not counted, so a re-run
reports 0.

Exit codes: `0` = success (row counts verified), `1` = count mismatch or a sampled row missing in Postgres, `2` = connection/import error, or a
source that is not a MetadataStore database (not SQLite, or none of the four tables) — Postgres is not
contacted and nothing is reported as passed.

All inserts use `ON CONFLICT DO NOTHING` — safe to re-run after a partial failure. The source SQLite file is never modified.

Requires `pip install novafabric[server]` (psycopg3).

#### nova db upgrade

Run `alembic upgrade <revision>` for the selected migration track. Two
parallel Alembic tracks exist (ADR-0211 D5): the **MetadataStore** tier
(default — unchanged behavior) and the **registry/server** database (the DB
the server lifespan opens and `nova backup create --profile pg` dumps; the
startup schema-skew guard names this track). `--track registry` is
**experimental**.

```bash
# MetadataStore tier (default; reads NOVAFABRIC_METADATA_DB_PATH,
# defaults to $NOVAFABRIC_HOME/metadata.db)
nova db upgrade

# MetadataStore tier on Postgres (reads NOVAFABRIC_METADATA_DSN)
export NOVAFABRIC_METADATA_DSN="postgresql://nova:pass@host:5432/novafabric"
nova db upgrade --backend postgres

# Registry/server DB (experimental, ADR-0211): SQLite registry
nova db upgrade --track registry --backend sqlite

# Registry/server DB on Postgres (reads NOVAFABRIC_POSTGRES_DSN) — the
# command the schema-skew guard and the pg restore runbook name
export NOVAFABRIC_POSTGRES_DSN="postgresql://nova:pass@host:5432/nova"
nova db upgrade --track registry --backend postgres
```

Options:
- `--backend TEXT` — `sqlite` (default) or `postgres`
- `--track TEXT` — `metadata` (default) or `registry` (experimental)
- `--revision TEXT` — alembic revision target (default `head`)

Environment variables consumed:
- `NOVAFABRIC_METADATA_DB_PATH` — SQLite database path (metadata track; default
  `$NOVAFABRIC_HOME/metadata.db`). The same path the runtime MetadataStore opens.
- `NOVAFABRIC_DB_PATH` — **not** read by the metadata track: it names the registry DB.
  Before the L20 fix (2026-10-23) it was, so exporting it for the registry made
  `nova db upgrade` run the MetadataStore migrations against `registry.db`; when it is
  set and `NOVAFABRIC_METADATA_DB_PATH` is not, the command prints a note.
- `NOVAFABRIC_METADATA_DSN` — Postgres DSN (metadata track)
- `NOVAFABRIC_HOME` — registry DB location (registry track, sqlite)
- `NOVAFABRIC_POSTGRES_DSN` — Postgres DSN (registry track; never printed)

The registry-track migration trees are packaged into the wheel
(`novafabric/migrations/registry/`), so `--track registry` works from an
installed package, not only a source checkout.

**Version tables** (works today, new in v0.110.0). The registry track stamps
`alembic_version`; the MetadataStore track stamps `alembic_version_metadata`, so
both can migrate the same database in either order. Before it migrates, the
MetadataStore track moves a stamp an earlier build left in `alembic_version`, once,
and refuses (non-zero exit, nothing changed) when the two tables disagree
([upgrade guide §4b](ops/upgrade-guide.md#4b-the-metadatastore-version-table-and-the-one-time-stamp-move)).

**Requires the `server` extra.** Both tracks run alembic and SQLAlchemy, which ship in
`pip install 'novafabric[server]'`, not in the base install. Without them the command
exits `2` before touching any database, names the missing modules and prints that install
command. Local mode does not need `nova db upgrade`: the local SQLite registry and
MetadataStore create their own tables on first use.

Exit codes: `0` = success, `1` = alembic/database failure (registry track),
`2` = config/connection error, or the `server` extra is not installed.

---

### nova server start

Start the multi-user REST API server. Per [ADR-0017](./decisions.md) and [ADR-0029](./decisions.md).

```bash
nova server start
nova server start --backend postgres
nova server start --config /etc/novafabric/server.yaml
nova server start --host 0.0.0.0 --port 7433

# Horizontal scaling (v0.98.0, experimental) — requires the postgres backend
nova server start --backend postgres --workers 4

# Machine-parseable logs with per-request correlation ids (v0.98.0, experimental)
nova server start --log-format json
```

The server reads `~/.config/novafabric/server.yaml` by default; only `--config` points it
elsewhere (there is no config-path environment variable). The default file is optional:
when it is absent the server uses built-in defaults plus the environment. A file named
with `--config` is not optional: if it does not exist, is not a regular file, cannot be
read, is not valid YAML, or is not a YAML mapping, the command exits `2` with an error that
names the path (and, for YAML, only the line and column, never the file's content). The
same rule, and exit code `2`, applies to `--config` on `nova server saml-metadata`,
`nova server revoke-role`, `nova server usage` and `nova server scim-map-group --list`.
`nova server scim-map-group` without `--list` edits the file and creates it when absent. `NOVAFABRIC_SERVER_*` environment
variables override the file, and CLI flags override both. Secrets (`postgres_dsn`,
`offline_key_path`, `scim_token`, `local_token`) are ignored in the YAML and come only from the
environment (`NOVAFABRIC_POSTGRES_DSN`, `NOVAFABRIC_OFFLINE_KEY_PATH`, …). Keys the server does
not read, at any depth, are ignored too; a warning on stderr names each one (`rate_limit`,
`oidc.issuer_ur`), never its value. See [`docs/ops/server-deployment.md`](ops/server-deployment.md)
for config examples.

With the `postgres` backend and `NOVAFABRIC_POSTGRES_DSN` unset or blank, the server does not
start: it exits `2` and creates no database. Set the DSN, or select the `sqlite` backend.

**Single-tenant scope (ADR-0178).** Capsule storage is **not partitioned per
organization** — organizations and workspaces scope the *registry* tier, not
capsule bytes. The server therefore refuses to start when more than one
organization exists, unless you acknowledge this with
`--i-accept-shared-capsule-store`. Single-organization deployments (the default,
and what the bootstrap creates) are unaffected. Per-tenant capsule partitioning
is pending a security review; until it lands, do not rely on organizations for
capsule isolation.

Options:
- `--config, -c FILE` — path to server YAML config (default: `~/.config/novafabric/server.yaml`, optional). A path given here must be a readable YAML mapping, or the command exits `2`
- `--backend TEXT` — `sqlite` (default) or `postgres`, which needs `NOVAFABRIC_POSTGRES_DSN` (otherwise exit `2`)
- `--host TEXT` — bind address (default from config or `127.0.0.1`)
- `--port, -p INTEGER` — bind port (default from config or `7433`)
- `--insecure-no-auth` — disable local-token auth; anonymous admin (ADR-0184). Loopback only unless also passing `--i-know-this-is-public`. Every such start appends a `server.insecure_no_auth` entry to the hash-chained audit log (`NOVAFABRIC_AUDIT_LOG_PATH`); if that entry cannot be written, the server refuses to start. In this mode a request from a web page is refused with 403 (works today): an `Origin` that does not name the host asked, and, on every connection, a `Host` that is not `localhost`, an IP address or the `--host` name. List every other name that clients, proxies, sidecars or healthchecks use for the server, such as a compose or Kubernetes service name, in `NOVAFABRIC_SERVER_ALLOWED_HOSTS` (comma-separated, no scheme or port)
- `--i-know-this-is-public` — second confirmation required to combine `--insecure-no-auth` with a non-loopback `--host`
- `--i-accept-shared-capsule-store` — acknowledge the unpartitioned capsule store and run multiple organizations anyway. Env: `NOVAFABRIC_SERVER_I_ACCEPT_SHARED_CAPSULE_STORE`
- `--workers, -w INTEGER` — uvicorn worker processes for horizontal scaling (default `1`, **experimental**, v0.98.0). Values `>1` require `--backend postgres` — multiple processes cannot safely share a SQLite file — and launch the app through an import-string factory (`server/factory.py`) so each worker reconstructs its config from the config file and environment
- `--log-format TEXT` — `text` (default) or `json` (**experimental**, v0.98.0). JSON emits one object per log record including the request-correlation id. Env: `NOVAFABRIC_SERVER_LOG_FORMAT`; the CLI exports it so `--workers` processes inherit the format
- **Step-up fresh-auth for destructive actions (ADR-0246, experimental, default off).** With `step_up: {enabled: true, max_age_seconds: 300}` (or env `NOVAFABRIC_SERVER_STEP_UP_ENABLED=1`), role grant/revoke and capsule delete/bulk-delete additionally require the caller's OIDC authentication to be fresh (`auth_time`/`iat` within the window) — a stolen-but-valid session is no longer enough to destroy evidence; stale auth gets 401 `step_up_required`. Credentials without a freshness signal (API keys, local token) are exempt in this slice. Role grant/revoke now also writes the hash-chained audit log (`role.assign`/`role.revoke`), not only the dashboard log
- **Listener TLS (ADR-0241, experimental).** Set the `tls:` block in the config file (`enabled`, `cert_path`, `key_path`) or env `NOVA_TLS_ENABLED=1` + `NOVA_TLS_CERT_PATH` + `NOVA_TLS_KEY_PATH` to serve HTTPS natively (works with `--workers`). Fail-closed at launch: missing material or a group/world-readable key refuses to start. The reverse-proxy posture remains supported; native TLS exists for deployments (HPC nodes, VMs) that have no proxy

**Request correlation (v0.98.0, experimental).** Every request carries an id — taken from an inbound
`X-Request-ID` header (sanitised: safe characters, max 128, otherwise regenerated to block log
injection) or freshly generated — echoed on the response and attached to every log record, so a
request can be traced across access logs, audit events, and SIEM egress.

**Connection pooling (ADR-0221, experimental, opt-in).** Set `NOVAFABRIC_METADATA_DB_POOL=1` to
back the Postgres metadata store with a psycopg pool (`NOVAFABRIC_METADATA_DB_POOL_MIN` /
`_MAX`, default `1`/`10`). Off by default; SQLite is unaffected. Pool utilisation is exported as
the `nova_db_pool_in_use` / `nova_db_pool_size` gauges, sampled at scrape time.

---

### nova server issue-token

Issue a signed offline JWT for airgapped or SLURM deployments. Per [ADR-0018](./decisions.md).

```bash
nova server issue-token --subject user@example.com --roles writer --expires-in 90d
nova server issue-token --subject ci-runner --roles reader,writer --expires-in 30d
nova server issue-token --subject admin@cluster --roles admin \
  --key-path /etc/novafabric/keys/offline-key.pem
```

Prints the raw JWT to stdout. If the key file does not exist, a new ed25519
keypair is generated.

Options:
- `--subject TEXT` (required) — token subject (email or identifier)
- `--roles TEXT` — comma-separated roles: `reader`, `writer`, `admin`, `auditor` (default: `reader`)
- `--expires-in TEXT` — token lifetime, e.g. `90d` or `30d`, from 1 to 3650 days (default: `90d`)
- `--key-path PATH` — ed25519 private key PEM, or its `.pub` sibling (the private key next to it signs); defaults to `NOVAFABRIC_OFFLINE_KEY_PATH` or `$NOVAFABRIC_HOME/keys/offline-key.pem`. A `.pub` with no private key beside it exits 2 (never regenerated over)

---

### nova server revoke-token \<token-id\>

Revoke an offline token by its `jti` claim, in one of two places.

**With `--server URL` (experimental)** — records the revocation in that server's
registry through `POST /v0/admin/offline-tokens/{jti}/revoke` (admin role).
Every offline-token request to that server checks the registry, so the token
returns HTTP 401 there on the next call, even when the server holds only the
`.pub` and never saw the token issued. Revoking an already-revoked token
succeeds and keeps the first record. Each server has its own registry: run the
command once per server that accepts the token.

**Without `--server`** — marks the token revoked in the local token store that
`issue-token` wrote: `<key-stem>-tokens.db`, next to the key that `--key-path`
(or `NOVAFABRIC_OFFLINE_KEY_PATH`) names. Exits 1 if that store has no record of
the `jti`.

⚠ **A local revocation reaches only a server that reads the same file.** The
server looks for `<key-stem>-tokens.db` beside its own
`NOVAFABRIC_OFFLINE_KEY_PATH`. On the issuing host, or on a shared filesystem
where both paths resolve to the same file, the token returns HTTP 401 on the
next API call. In the recommended setup — tokens issued on one trusted machine,
servers given only the `.pub` — the server has no such file, never sees the
revocation, and keeps accepting the token until it expires. Use `--server` for
such a server.

```bash
nova server revoke-token 01HX7K4P9DPBYK2WX01HXAY7M
nova server revoke-token 01HX7K4P9DPBYK2WX01HXAY7M \
  --server https://nova.example.com --token "$ADMIN_TOKEN" --reason "laptop lost"
```

Arguments:
- `TOKEN_ID` (required) — the `jti` value from the issued JWT

Options:
- `--key-path PATH` — either file of the ed25519 keypair; locates
  `<key-stem>-tokens.db` beside it (local mode only; an error with `--server`)
- `--server URL` — revoke in this server's registry instead of the local store
- `--token TOKEN` — admin bearer token for `--server` (default:
  `NOVA_ADMIN_TOKEN`, then the stored `nova login` credentials)
- `--reason TEXT` — reason stored with the revocation (`--server` only, ≤ 1024
  characters)

Exit codes: `0` revoked or already revoked · `1` the server or local store
refused, or the server could not be reached, or it answered without confirming
the revocation · `2` usage error (bad token id or URL, `--token`/`--reason`
without `--server`, `--key-path` with `--server`).

---

### nova server assign-role \<user\> \<role\>

Record a local role for a user. Writes to the `role_assignments` table on the
active backend. Per [ADR-0018](./decisions.md).

⚠ A row is consulted only once the workspace/org model is in use (at least one
scoped membership or service account, ADR-0178). Until then it grants nothing,
and the command prints `Role '<role>' recorded for '<user>'` plus a
`warning: this assignment is not in force` on stderr (exit 0) instead of
`assigned to`. Grant a role in a stock deployment through the token itself (OIDC
`nova_roles`/`roles` claim, or `nova server issue-token --roles`). A row never
widens an API key or an offline token issued with `--roles`: those carry their
whole grant.

```bash
nova server assign-role user@example.com writer
nova server assign-role ci-runner@cluster reader --assigned-by ops-team
```

Valid roles: `reader`, `writer`, `admin`, `auditor`.

Arguments:
- `USER` (required) — subject (email or identifier)
- `ROLE` (required) — role to assign

Options:
- `--assigned-by TEXT` — who is making the assignment (default: `cli`)
- `--db-path PATH` — SQLite database path (overrides default)

REST equivalent (per [ADR-0060](./decisions.md)):
```bash
curl -X POST http://localhost:7433/v0/admin/roles \
  -H "Authorization: Bearer $ADMIN_TOKEN" \
  -d '{"subject": "user@example.com", "role": "writer"}'
```

---

### nova server revoke-role \<user\> \<role\>

Revoke a role from a user. Per [ADR-0060](./decisions.md);
enforces the **last-admin lockout invariant** at the store layer — if revoking
would leave `role_assignments` with no `admin` row AND the server config has no
OIDC (`oidc.issuer_url` + `oidc.audience` in the YAML read via `--config`, default
`~/.config/novafabric/server.yaml`), the command refuses with exit code 2. With
OIDC configured, JWT-claim admins can still log in, so the revoke is allowed. (The
guard used to key on a `NOVA_OIDC_ISSUER` env var that the server never reads.)
The count and the delete run in one write transaction (`BEGIN IMMEDIATE`), so two
concurrent revokes of the last two admins can no longer both succeed: the second one
waits for the first to commit, then is refused.

```bash
nova server revoke-role user@example.com writer
nova server revoke-role old-bot@cluster admin --db-path /opt/nova/registry.db
```

Arguments:
- `USER` (required) — subject (email or identifier)
- `ROLE` (required) — role to revoke

Options:
- `--db-path PATH` — SQLite database path (overrides default)
- `--config PATH` / `-c` — server YAML config whose `oidc:` block decides the
  lockout guard (default `~/.config/novafabric/server.yaml`)

Exit codes:
- `0` — success (role revoked)
- `1` — assignment not found, or other generic failure
- `2` — refused by last-admin lockout guard

REST equivalent:
```bash
curl -X DELETE http://localhost:7433/v0/admin/roles/user@example.com/writer \
  -H "Authorization: Bearer $ADMIN_TOKEN"
```

---

### nova server scim-map-group \<group\> \<role\> (experimental, ADR-0139 D3)

Declare, `--remove`, or `--list` IdP-group → RBAC-role mappings in the server's
YAML config (`scim.group_role_map`, [ADR-0029](./decisions.md)),
per [ADR-0139](./decisions.md) D3. SCIM group membership then
grants/revokes the mapped role through the `/scim/v2/Groups` routes. `--list` reads the
effective loaded config; setting or removing a mapping edits the YAML in place — a running
server picks up the change on restart. Scope: single server.

```bash
nova server scim-map-group Engineering writer
nova server scim-map-group SRE-Admins admin
nova server scim-map-group Engineering --remove
nova server scim-map-group --list
nova server scim-map-group --list --config /opt/nova/server.yaml
```

Arguments:
- `GROUP` — IdP group `displayName` (omit only with `--list`)
- `ROLE` — RBAC role: `reader`, `writer`, `admin`, `auditor`, `promoter`, `approver` (omit with `--remove` or `--list`)

Options:
- `--remove` — remove the mapping for `GROUP` instead of setting it
- `--list` — print the effective group→role map and exit
- `--config PATH` — server YAML config path (default: `~/.config/novafabric/server.yaml`)

---

### nova server list-scim-events (experimental, ADR-0139 D5)

Read-only append-only audit trail of SCIM provisioning: who was provisioned or
deprovisioned, when, and every group→role remap. Scope: single server.

```bash
nova server list-scim-events
nova server list-scim-events --subject alice@example.com
nova server list-scim-events --json
```

Options:
- `--subject TEXT` — filter the trail to one subject (`userName`)
- `--json` — emit the events as a JSON array for tooling
- `--db-path PATH` — SQLite database path (overrides default)

---

### nova server flush-jwks-cache

Force the running server to re-fetch its JWKS from the OIDC provider. Use
after rotating signing keys at the identity provider.

```bash
nova server flush-jwks-cache --server http://nova.example.com:7433
nova server flush-jwks-cache --server http://localhost:7433 --token "$ADMIN_TOKEN"
```

Options:
- `--server TEXT` — server URL (default: `http://localhost:7433`)
- `--token TEXT` — Bearer token with `admin` role; can also be set via `NOVA_ADMIN_TOKEN` or by running `nova login` first

---

### nova server saml-metadata

**Experimental (ADR-0138, partial slice).** Emit this server's SAML 2.0
Service Provider metadata XML (entity ID, ACS URL, SP signing certificate) so
an IdP administrator can register NovaFabric as an SP. Read-only, no side
effects. Requires a `saml:` block with `enabled: true` in the server config
([ADR-0138](./decisions.md),
spec).

```bash
nova server saml-metadata
nova server saml-metadata --config /etc/novafabric/server.yaml > sp-metadata.xml
```

Options:
- `--config, -c PATH` — server YAML config file (default: `~/.config/novafabric/server.yaml`)

Honest status: the `server.saml` config block, this metadata emitter,
attribute→role mapping, and the assertion validation policy are implemented;
**live SAML login is not** — the assertion consumer endpoint refuses (HTTP 501)
until the ADR-0138 D5 XML-signature library clears the ADR-0024
transitive-license gate. NovaFabric never consumes an assertion without
verified signatures.

---

### nova server api-key create (experimental, ADR-0193)

**Experimental (ADR-0193, first slice).** Create a first-class API key
`nvfk_<key_id>_<secret>` bound to an owning principal and a role set from the
existing RBAC vocabulary (`reader`, `writer`, `admin`, `auditor`). Only the
sha256 of the secret is stored — the full key is printed **once** and cannot
be recovered later. Creation is appended to the hash-chained audit log
(spec).

```bash
nova server api-key create --owner alice@example.com --roles reader
nova server api-key create --owner svc:ci-bot --roles reader,writer --expires-in 90d
```

Requests then authenticate with `Authorization: Bearer nvfk_...`; the server
resolves the key before any JWT parsing, so keys work in both OIDC and local
modes.

Options:
- `--owner TEXT` (required) — owning principal (user or `svc:<name>`). A `svc:<name>` key is refused once the service account of that name is disabled; no account record is needed to create one
- `--roles TEXT` — comma-separated roles (default: `reader`)
- `--workspace TEXT` — optional workspace scope (ADR-0178). Used for usage attribution; enforced at request time only when the server sets `api_keys.enforce_workspace_binding` (ADR-0294, experimental)
- `--expires-in TEXT` — optional lifetime, e.g. `90d`, from 1 to 3650 days like the REST API's `expires_in_days` (default: no expiry)
- `--created-by TEXT` — actor recorded in the audit log (default: `cli`)
- `--db-path PATH` — SQLite database path (overrides default)

Honest status (**experimental**): `create`, `list`, `revoke` and `rotate`
(successor key with an overlap window) all work today, and the server records a
coarse `last_used_at` per key (shown by `list --json`).

---

### nova server api-key list (experimental, ADR-0193)

List API keys — metadata only (key_id, owner, roles, workspace, created,
expiry, status). The listing never includes a secret or its hash: the secret
itself is not stored, and `list` does not return the stored sha256.

```bash
nova server api-key list
nova server api-key list --json
```

Options:
- `--json` — emit a JSON array for tooling
- `--db-path PATH` — SQLite database path (overrides default)

---

### nova server api-key revoke \<key-id\> (experimental, ADR-0193)

Revoke an API key by its public `key_id` — effective on the next request
(verification is a DB lookup; there is no token-style revocation-propagation
gap). The revocation is appended to the hash-chained audit log.

```bash
nova server api-key revoke a1b2c3d4
```

Arguments:
- `KEY_ID` (required) — the public key identifier shown by `create` and `list`

Options:
- `--revoked-by TEXT` — actor recorded in the audit log (default: `cli`)
- `--db-path PATH` — SQLite database path (overrides default)

Exit codes:
- `0` — success (key revoked)
- `1` — key_id not found, or other failure

---

### nova server api-key rotate \<key-id\> (experimental, ADR-0193)

Rotate an API key: mint a **successor** with identical bindings (owner, roles,
workspace, expiry) and print it **once**. Both the predecessor and successor
stay valid for a bounded, configurable **overlap window**; after it elapses the
predecessor is auto-revoked at verify time (checked on the next request — there
is no background job). A zero-downtime credential swap for deployed agents.
Both transitions are appended to the hash-chained audit log. A key rotates
once: rotating it again (a retry, inside or after the window) is refused, so
the predecessor's window is never extended; rotate the successor instead.

```bash
nova server api-key rotate a1b2c3d4
nova server api-key rotate a1b2c3d4 --overlap-seconds 3600
```

Arguments:
- `KEY_ID` (required) — the public key identifier to rotate

Options:
- `--overlap-seconds INT` — overlap window in seconds during which BOTH keys
  verify (default: `NOVA_API_KEY_ROTATE_OVERLAP_S`, or `86400` = 24h)
- `--rotated-by TEXT` — actor recorded in the audit log (default: `cli`)
- `--db-path PATH` — SQLite database path (overrides default)

Exit codes:
- `0` — success (successor printed once)
- `1` — key_id not found, key already revoked or rotated, or other failure

> The successor key is shown once and cannot be recovered — store it
> immediately. `last_used_at` (coarse, at most one write per
> `NOVA_API_KEY_LASTUSED_INTERVAL_S`, default daily) is surfaced by `list --json`.

The same lifecycle is also available over REST at the admin-gated
`/v0/api-keys` resource (`POST` create, `GET` list, `DELETE {key_id}` revoke,
`POST {key_id}/rotate`); the dashboard admin console reads it read-only via
`GET /api/admin/api-keys`.

---

### nova server usage reconcile (experimental, ADR-0208)

Compare the metered usage ledger with the capsule store and report the drift
(derived minus metered). The metered side is the **lifetime** total — rollups
pruned past `usage.rollup_retention_months` are carried forward — so it
covers the same whole-history window as the store and a retention prune is
never reported as drift (`GET /v0/usage`'s `drift` block uses the same
lifetime figure). **Report-only by default.** With `--apply` and a non-zero drift,
append one signed (±) adjustment row per drifting metric (`capsules_created`,
`bytes_stored`) to the **`default` workspace only** — `attribution =
'reconciliation'`, `ref = 'recon:<timestamp>'`. Existing rows and counters
are never rewritten. Concurrent `--apply` runs are serialized by the SQLite
write lock, so a drift is booked at most once. `--apply` exits `1` and writes
nothing when the store scan stopped at its entry budget (the derived side is
then a lower bound); a report-only run then marks the derived and drift lines
"lower bound (scan truncated)" and the `--json` report carries
`"truncated": true` (the field is `false` otherwise). Every run appends a `usage.reconcile` entry to the
hash-chained audit log.

```bash
nova server usage reconcile
nova server usage reconcile --json
nova server usage reconcile --apply --actor alice@example.com
```

Options:
- `--apply` — append the adjustment rows (default: report only)
- `--capsule-dir PATH` — capsule store to measure (default: the server's)
- `--actor TEXT` — actor recorded on the ledger rows and audit entry (default: `cli`)
- `--json` — emit the result as JSON
- `--config PATH` — server YAML config (retention keys, `db_path`)
- `--db-path PATH` — SQLite database path (overrides the config)

Exit codes:
- `0` — success (report printed; adjustment appended when `--apply`)
- `1` — refused (a negative adjustment would take `default` below zero) or
  the adjustment committed but its audit entry failed
- `2` — invalid server config

### nova server usage export (experimental, ADR-0208)

Chargeback export: one row per `(period, org, workspace, metric)` for a range
of `YYYY-MM` periods, deterministically sorted in that order. Finalized
periods come from the monthly rollups (`status` `final`); not-yet-finalized
periods, always including the current one, from the live counters
(`provisional`). CSV is RFC 4180 (CRLF, header row) with formula-injection-safe
text cells (leading `= + - @` TAB CR LF, checked after NFKC normalization and
after leading whitespace, gets a `'` prefix); NDJSON is one sorted-key object per line. Read-only.

```bash
nova server usage export --from 2026-07 --to 2026-09
nova server usage export --from 2026-09 --format ndjson --workspace ml-platform
nova server usage export --from 2026-09 -o chargeback-2026-09.csv
```

Options:
- `--from YYYY-MM` — first period (default: current UTC period)
- `--to YYYY-MM` — last period, inclusive (default: `--from`; at most 120 periods)
- `--format csv|ndjson` — output format (default: `csv`)
- `--workspace SLUG` / `--org SLUG` — exact-match filters
- `--output`, `-o PATH` — write to a file instead of stdout
- `--config PATH` / `--db-path PATH` — as for `reconcile`

Columns: `period, org, workspace, metric, total, status, finalized_at`.

Exit codes:
- `0` — success (an empty range prints the header only)
- `2` — invalid `--format`, malformed / inverted / over-wide period range, or
  invalid server config

---

### nova login

**Experimental — demo device grant only.** Logs in through the server's *demo*
Device Authorization Grant endpoints (`/v0/auth/device/code`), which a server
mounts only with `NOVAFABRIC_SERVER_DEMO_DEVICE_GRANT=1` (off by default).
It does **not** contact your identity provider, and the server's API does not
accept the HS256 token it stores (requests with it get 401). RFC 8628 against
the IdP ([ADR-0018](./decisions.md)) is **planned**, not implemented.
Credentials are stored in `~/.config/novafabric/credentials.json` at mode `0600`.

```bash
nova login --server http://localhost:7433   # a server started with the demo grant on
```

Against a server without the demo grant (the production default) the command
exits 1 and says so, instead of printing a bare `404 Not Found`. After a demo
login it prints a `warning:` on stderr that the token is not accepted. For a
real server, send an IdP-issued token as `Authorization: Bearer <token>`, or use
an API key or an offline token (`nova server issue-token`).

Options:
- `--server TEXT` — server URL (default: `http://localhost:7433`)

Local CLI commands (`nova capture`, `nova validate`, `nova replay`, etc.) never
require credentials — authentication is only needed for server-mode operations.

---

### nova logout

Remove stored credentials for a NovaFabric server.

```bash
nova logout --server http://nova.example.com:7433   # remove one server
nova logout                                           # remove all servers
```

Options:
- `--server TEXT` — server URL to log out of; omit to remove all stored credentials

If `credentials.json` exists but cannot be read as a JSON object (unreadable, corrupt, not an
object), `nova logout --server URL` exits 1 and removes nothing; `nova logout` without
`--server` replaces it with an empty store and says so. `nova login` exits 1 on such a file
before contacting the server, instead of overwriting it.

---

## Backup, restore, and support diagnostics (experimental)

Evidence-grade operational tooling: signed local backup sets with offline
verification (ADR-0181), a verification-gated restore path, and a secret-safe
diagnostics tarball for support (ADR-0187).

### nova backup create (experimental, ADR-0181 / ADR-0216)

Create a backup set covering **every persistent local store** (ADR-0216):
registry, capsules, incidents, metadata, the PII DEK store, seal transparency
log, TSA nonces, ratchet state, dashboard state, spool, the audit log, and a
secret-redacted config. SQLite stores are snapshotted with the online-backup
API, so live writers are safe; `dashboard.duckdb` is snapshotted via DuckDB's
own consistent-copy mechanism (skipped honestly when a live `nova serve`
holds the writer lock — it is a rebuildable derived cache). The signed
manifest carries a **coverage table**: what was NOT captured is recorded,
never silent. The `pg` profile adds a `pg_dump` member; the `manifest`
profile (WORM object-store deployments) records chain heads + checkpoints
instead of blobs. Signing keys are excluded unless `--include-keys`.
Connection strings are treated as secrets: the DSN never appears in the set,
the manifest, or any output. A symbolic link under `capsules/`, `runs/`, `spool/` or
`seal/ratchet/` refuses the backup (exit 1, no set written); the copy never follows a link.
See [Concepts](concepts.md#links-inside-a-capsule-are-never-followed-works-today).

> **Custody note:** the default set includes the PII DEK store (`dek.db`) so
> restored PII stays readable — treat backup sets as sensitive artifacts and
> store them encrypted at rest. Crypto-shred replay on restore destroys again
> every key the audit log records as destroyed: retention-sweep shreds, and
> erasures through `nova pii erase`, the REST erasure routes and the erasure
> queue. An erasure logged before key fingerprints were recorded cannot be
> matched to a key; the replay counts it and does not replay it.

```bash
nova backup create
nova backup create -o /mnt/backups/
nova backup create -o nightly.tar.gz --include-keys
nova backup create --profile pg --dsn postgresql://…  -o pg-nightly.tar.gz
nova backup create --profile manifest --backend s3 -o manifest-set.tar.gz
```

Options:
- `--output, -o PATH` — target `.tar.gz` file (or existing directory). Default: `./nova-backup-<set_id>.tar.gz`
- `--home PATH` — NovaFabric home to back up (default: `NOVAFABRIC_HOME` or `~/.novafabric`)
- `--profile TEXT` — backup profile: `local` (SQLite deployment), `pg` (adds a `pg_dump --format=custom` member), or `manifest` (chain heads + checkpoints against a WORM object store, no blobs). Default: `local`
- `--dsn TEXT` — Postgres DSN for `--profile pg` (default: `NOVA_DSN` or `NOVAFABRIC_POSTGRES_DSN`). Never logged; the manifest stores only the redacted host/dbname
- `--include-keys` — ALSO pack the signing keyring and `novaseal.yaml` + its key/cert PEMs (ADR-0216 D4). Default off; a set created with this flag requires key-custody care
- `--backend TEXT` — object-store backend for `--profile manifest`: `local | s3 | minio | ceph_rgw | azure_blob | gcs` (env: `NOVA_OCS_BACKEND`)
- `--tenant TEXT` — scope the manifest listing to these tenant(s) (repeatable)
- `--wal-db PATH` — `--profile manifest`: the object-store client's local WAL database to check. Pending **and dead-lettered** uploads in it are in no chain, so the set refuses them; a path that does not exist is refused. Without it the WAL is **not** checked and the command says so (releases up to v0.107.0 never checked it from the CLI at all: the refusal could not fire)
- `--allow-pending-wal` — proceed with `--profile manifest` even when the local WAL has pending or dead-lettered un-chained uploads (the gap is recorded in the listing); default: refuse
- `--deep` — `--profile manifest`: fully verify every chain at create time, not just pin the heads

Exit codes: `0` (set created), `1` (backup error).

---

### nova backup verify (experimental, ADR-0181)

Verify a backup set offline against its manifest. Recomputes every member's
SHA-256 and, when the set is signed, verifies the manifest's DSSE envelope.
Requires no live deployment, network, or private keys. A set that lists no
members, or that holds an entry its manifest does not list (an added file, or a
second entry under a listed name; directory entries are ignored), fails.

```bash
nova backup verify nova-backup-01J....tar.gz
nova backup verify set.tar.gz --signer-key /etc/novafabric/seal.crt
nova backup verify set.tar.gz --signer-key sha256:3f1c…
```

Options:
- `<set-path>` (positional, required) — backup-set archive (`.tar.gz`) to verify offline
- `--signer-key VALUE` — **experimental** (ADR-0331). Pin the set's signer: a PEM public key
  file, a PEM certificate file, or a `sha256:` SPKI fingerprint as this command prints it. The
  set then passes only if a signature that verifies on its own was made with that key. Only the
  key counts, not the certificate: a re-issued certificate for the same key still matches, and
  certificate validity dates play no part. A set signed with another key, an unsigned set, or an
  invalid signature fails (exit 1) and the error names both the set's signer key and the pinned
  one. Without the flag the check is integrity only, as described below.

Exit codes: `0` (all members and signature verify, and with `--signer-key` the signer matches),
`1` (any mismatch, including a signer that does not match the pinned key), `2` (the
`--signer-key` value is unusable: a file that cannot be read, holds no PEM public key or
certificate, or is larger than 1 MiB, or a malformed fingerprint; the set is not checked).

**What the signature check shows (works today).** The DSSE envelope carries its signer's
certificate, and the signature is checked under that certificate's key. A valid signature shows
the manifest was signed by the key the set carries. It does not show that this deployment signed
it: anyone who rewrites a set can sign it again with a key of their own, and it still verifies.
The output therefore names the signer key as `sha256:` over its DER SubjectPublicKeyInfo, counting
only signatures that verify on their own. Pass `--signer-key` to compare it with a key you trust,
or compare it yourself with your signing certificate's key, offline:

```bash
openssl x509 -in <cert_path from novaseal.yaml> -pubkey -noout \
  | openssl pkey -pubin -outform DER | sha256sum
```

The pinned key is the trust anchor (ADR-0331): record your deployment's fingerprint somewhere a
writer of the backups cannot also change. A fingerprint stored next to the sets protects nothing.
After a signing-key rotation, sets signed with the older key verify only against the older
fingerprint. Validating the signer through a CA chain is **future design**.

---

### nova restore \<set-path\> (experimental, ADR-0181 / ADR-0211)

Restore a backup set, then run the verification chain. The verified
manifest's profile drives dispatch — there is no restore-side `--profile`
flag. Normative order (ADR-0181/0216/0217): verify the set → prepare the home
→ extract (sensitive members restored 0600; external-origin members such as
the audit log restored to their real roots, never silently overwritten) →
migrate to head → replay crypto-shreds (shredded data stays shredded — a
moved-aside live audit log is also replayed, so shreds applied after the
backup survive; completed `nova pii erase` / REST / queue erasures are replayed
by key fingerprint — a DEK protects only PII captured with `--pii-subject`) → advance regressed ratchet epochs → storage, seal-log, and
per-store integrity checks. The restore is complete ONLY when verification
passes — there is no flag to skip it. A set whose listed member is a link (symlink or
hard-link tar entry) is refused before the home is touched, and no member is ever written
through a link at its destination.

`pg`-dump sets restore automatically (ADR-0217): a non-empty target DB is
refused without `--force`. With `--force`, a pre-flight first refuses a schema
that holds an extension or a dump script psql could run a command from, a safety
dump is taken into the `.pre-restore-…/` directory, and the dump's schemas are
replaced and the dump replayed in one `psql` transaction (needs `psql`); an empty
target is restored with `pg_restore` in one transaction. Failure leaves the DB
unchanged. Then alembic migrations, manifest-anchored
row counts, and RLS enforcement are verified. `manifest`-only sets verify
every pinned chain head against the live bucket and rebuild the metadata DB
from the chain.

```bash
nova restore nova-backup-01J….tar.gz
nova restore set.tar.gz --home /srv/novafabric --force
nova restore pg-nightly.tar.gz --dsn postgresql://…
nova restore manifest-set.tar.gz --backend s3 --sample 10
```

Options:
- `<set-path>` (positional, required) — backup-set archive (`.tar.gz`) to restore from
- `--home PATH` — target NovaFabric home (default: `NOVAFABRIC_HOME` or `~/.novafabric`)
- `--force` — restore into a non-empty home: existing data is moved aside into a timestamped `.pre-restore-…/` directory (never deleted). For a pg-dump set, also overwrite a target database that has tables: after a safety dump, its schemas are replaced in one transaction (needs `psql`)
- `--restore-keys` — restore `key_material` members from a set created with `--include-keys` (ADR-0216 D4); default off — the opt-in is required on both sides
- `--dsn TEXT` — target Postgres DSN when restoring a pg-dump set (default: `NOVA_DSN` or `NOVAFABRIC_POSTGRES_DSN`). Never logged
- `--backend TEXT` — object-store backend when restoring a manifest-only set (env: `NOVA_OCS_BACKEND`)
- `--sample INT` — manifest-only sets: spot-check this many capsule payload hashes against the live bucket (default: `0`)
- `--signer-key VALUE` — **experimental** (ADR-0331). Pin the set's signer, as for `nova backup verify --signer-key` (PEM public key or certificate file, or a `sha256:` SPKI fingerprint). A set not signed with that key fails the first step, verify-set, and nothing is written

Exit codes: `0` (restore + verification chain passed), `1` (any failed step, including a signer that does not match `--signer-key`), `2` (manifest-only set: the listed bucket is unreachable; or the `--signer-key` value is unusable, checked before the set is read).

---

### nova support-bundle (experimental, ADR-0187)

Write a redacted diagnostics tarball for support. The archive is written to this
computer only; nothing is uploaded. It contains ONLY allowlisted members:

| Member | Why it is there |
|---|---|
| `MANIFEST.txt` | Plain-text table of contents: what each file is, its size and how many `[REDACTED]`/`[USER]`/`[HOSTNAME]` placeholders it holds, what is missing and why, what is never collected, which rules ran, what to check before sharing |
| `doctor.json` | Storage health as `nova doctor --check-storage` sees it (backend, schema version, migration state, row counts), or the error that stopped the check |
| `versions.json` | NovaFabric, Python and OS versions, and which optional extras are fully installed |
| `env.txt` | `NOVAFABRIC_*`/`NOVA_*` variable **names** only, never values |
| `health.json` | Whether the data directory, registry and capsule directory exist; registry size; capsule count (no capsule is opened) |
| `config.redacted.yaml` | The server config, with secret-keyed values redacted; only if a server config exists, can be read and parsed, and is no larger than 1 MiB (4 MiB with its YAML aliases written out); otherwise the rest of the bundle is still written |
| `logs/*.log` | Redacted tails of `*.log` files modified within `--log-window-hours`, only if you keep logs in `NOVAFABRIC_LOG_DIR` or `$NOVAFABRIC_HOME/logs` (`logs/README.txt` says when none were found, and names any recent log left out because it could not be read or the 5 MiB log limit was used up) |
| `manifest.json` | SHA-256 and size of every other member, the redaction ruleset version and the local scrub version |

Two passes run on every member. **Redaction** (ruleset `v8`) replaces values
under secret-like keys (from `v8` a quoted value up to its closing quote), known credential shapes (from `v7` also Google API keys, GitLab
tokens and Stripe live keys) and the password of a URL's
userinfo (`postgresql://nova:[REDACTED]@db/nova`) whatever key holds them, plus
the whole value of an `Authorization` or cookie header, `Bearer` and `Basic`
credentials, JSON Web Tokens, the body of a PEM or PGP private-key block, signature,
token and `ticket` parameters in a URL query and the password in `curl -u user:password`; `v3` and earlier went by key names
only. Only regular `*.log` files are read; a symbolic link is skipped. Every
archive entry carries the bundle's creation time and the gzip header no file name. The **local identity scrub** (`v1`) replaces your home directory with `~`;
the name after any home prefix (`/home/`, `/Users/`, `C:\Users\`, also JSON-escaped
or URL-encoded), your user name right after `/scratch/`, `/work/`, `/tmp/` or
`/var/tmp/`, and your user name in a `user=` or `for user "…"` field with `[USER]`;
and this host's name, as a whole word matched case-sensitively, with `[HOSTNAME]`
(no DNS lookup is made). It is narrow on purpose so that diagnostic text survives: a
host name joined by `-` or `_` (`serve-<host>.log`) is kept, and `versions.json` is
not scrubbed. Tar entries carry no owner name or id. No collector reads tokens, keys,
capsule payloads, prompts or responses.

Redaction is pattern-based and is not a guarantee. Remote host names, IP
addresses and database user names are kept on purpose because they are often the
diagnosis. Log text can contain anything the program that wrote it logged.
The key-name rule takes time linear in the line length, so a very long log line
(a hex dump, a long identifier) does not stall the bundle.
**Review the archive before you share it** (`tar -tzvf`, then read `MANIFEST.txt`
and any `logs/` files). Scope: global (snapshots the whole installation).
See the [troubleshooting guide](ops/troubleshooting.md#support-bundles-what-is-collected-and-what-to-review).

```bash
nova support-bundle                     # default name in the current directory
nova support-bundle -o /tmp/diag.tar.gz
```

Options:
- `--output, -o PATH` — output tarball path (default: `./nova-support-bundle-<timestamp>.tar.gz`)
- `--log-window-hours INT` — collect only `*.log` files modified within this many hours; also recorded in the manifest (default: `24`)

Exit codes: `0` (bundle written), `1` (bundle error).

---

## Audit-log SIEM egress (experimental, ADR-0191)

Export local audit logs in SIEM-native formats. NovaFabric produces correctly
formatted, correctly redacted lines; the site's own shipper (Splunk UF,
Filebeat, Vector, Fluent Bit, rsyslog) does transport — there is no network
sender, no default endpoint, no background egress.

### nova audit-log export (experimental, ADR-0191)

One-shot export of an audit source over a time window, one entry per line, to
stdout or a file. The first output line is a manifest recording the
redaction-ruleset versions in force. Every line passes the deny-by-default
redaction pipeline (strict field allowlist plus the ADR-0187 support-bundle
secret ruleset) — non-allowlisted fields never leave.

For `--source audit` (the hash-chained log) the chain is re-verified during
the walk; `entry_hash`/`prev_hash` are exported verbatim in `jsonl` and ride
in the OCSF `unmapped` object, so a SIEM analyst can check that what the SIEM
holds is what the chain produced. In `ocsf` format, audit event types map onto
OCSF classes (API Activity 6003, Application Lifecycle 6002, Authentication
3002) per a mapping table kept in the maintainers' internal design notes (not published); fields
OCSF has no slot for are preserved verbatim under `unmapped` — no silent loss.

In `cef` format (for legacy ArcSight-style collectors) each entry becomes one
`CEF:0` event. The OCSF class selection above is reused, so the two formats
never disagree about what an event is; the CEF signature id keeps the **native**
`event_type`/`action` and the numeric OCSF class rides in `cs5`. The chain
hashes map to labelled custom strings (`cs1`=`entryHash`, `cs2`=`prevHash`) and
every remaining redacted field is packed into `cs6` as compact JSON — again, no
silent loss. The manifest line is itself a CEF event, so a `cef` stream is pure
CEF with no JSON line to special-case. The full mapping and escaping tables are in the maintainers' internal design
notes, which are not published.

There is no `server` source and none is planned: the server app writes its
route events into the same log as the dashboard, so `--source dashboard`
already covers them (OQ-038, resolved).

```bash
nova audit-log export
nova audit-log export --source audit --format ocsf --out audit.ocsf.jsonl
nova audit-log export --source audit --format cef --out audit.cef
nova audit-log export --source dashboard --since 2026-07-01T00:00:00Z
nova audit-log export --since 2026-07-01T00:00:00Z --until 2026-07-08T00:00:00Z
```

Options:
- `--source TEXT` — audit source: `audit` (hash-chained log) or `dashboard` (`nova serve` mutation log). Default: `audit`
- `--format TEXT` — output format: `jsonl` (native, zero-mapping-loss), `ocsf`, or `cef` (ArcSight CEF:0 for legacy collectors). Default: `jsonl`
- `--since TEXT` — inclusive ISO-8601 lower bound (naive timestamps are treated as UTC)
- `--until TEXT` — exclusive ISO-8601 upper bound (naive timestamps are treated as UTC)
- `--out PATH` — output file (default: stdout)

Exit codes: `0` (exported OK), `2` (bad parameters), `3` (chain verification
failed — the export is still written, so pipelines can alert on the tamper
evidence itself).

### nova audit-log tail (experimental, ADR-0191)

Streams audit entries to stdout as they are written, in the same three
formats and through the same redaction pipeline as `export`. This is a
foreground process **you** run — a systemd unit or a sidecar — not a
NovaFabric-managed daemon. There is no network sink and no default endpoint:
pipe stdout into your own shipper.

By default it starts at the end of the log (`tail` semantics); `--from-start`
replays the existing log first. Without `--follow` it makes one bounded pass
and exits, so it is safe in a script. Starting at the end, the chain check
anchors on the last entry already in the log, so the first new entry's
`prev_hash` is verified against it; the entries it skipped are not
re-verified (run `nova audit-log export` for the whole chain).

Log **rotation** (rename-based, as `logrotate` does by default) and in-place
**truncation** (`copytruncate`) are detected and followed; entries written
just before a rename are drained from the old file rather than lost. Chain
continuity *across* a rotation cannot be verified — the predecessor entry's
hash goes with the old file — so a restart is reported as a chain event
rather than passed off as an unbroken chain. Honest limit: a truncation that
is refilled past the old offset within a single poll interval is
indistinguishable from an append by size alone, and those entries are missed.

```bash
nova audit-log tail --follow | your-shipper
nova audit-log tail --follow --format cef --source dashboard
nova audit-log tail --from-start --format ocsf
```

With `--out` the sink is a **size-bounded rotating file** instead of stdout,
for a file shipper (Filebeat, Vector, Fluent Bit) to pick up. Rotation uses
the conventional numbered-suffix scheme (`audit.cef` → `audit.cef.1` → …),
happens *before* a write that would cross the threshold so a rendered record
is never split across two files, and deletes the generation beyond
`--backup-count`. With `--backup-count 0` the file is truncated instead of
kept, bounding disk use to `--max-bytes` total. Reopening appends rather than
truncating, so a restarted tailer does not destroy what it already shipped.

```bash
nova audit-log tail --follow | your-shipper
nova audit-log tail --follow --format cef --source dashboard
nova audit-log tail --from-start --format ocsf
nova audit-log tail --follow --format cef --out /var/log/nova/audit.cef
```

Options:
- `--source TEXT` — audit source: `audit` or `dashboard`. Default: `audit`
- `--format TEXT` — output format: `jsonl`, `ocsf`, or `cef`. Default: `jsonl`
- `--follow / --no-follow`, `-f` — keep running and render new entries as they arrive. Default: off (single bounded pass)
- `--from-start` — replay the existing log first, then follow
- `--poll-interval FLOAT` — seconds between polls when the log is idle. Default: `1.0`
- `--out PATH` — write to a rotating file instead of stdout
- `--max-bytes INT` — rotate `--out` at this size. Default: `10485760` (10 MiB)
- `--backup-count INT` — rotated generations to keep. Default: `5`

- `--syslog ADDRESS` — send RFC 5424 messages to a **local** syslog endpoint: a unix socket path (`/dev/log`) or a loopback `host:port`. No default.
- `--syslog-transport TEXT` — `auto` (unix for a path, else udp), `unix`, `udp`, or `tcp`. Default: `auto`

`--out` and `--syslog` are alternative sinks; passing both is an error.
A sink that cannot be set up (an `--out` path that cannot be opened for appending, such as
a directory, or a syslog port outside 1-65535) is reported in one line with exit 2.
If the sink fails while streaming (a full disk under `--out`, the syslog daemon gone), the
command stops with exit 2 and says that entries from that point on were not delivered; it
does not retry.

**Syslog sink.** Messages are RFC 5424 (`<134>1 <ts> <host> novafabric <pid>
audit-<format> - <line>`); the MSG body is byte-identical to what the other
sinks emit. TCP uses RFC 6587 octet counting so a stream receiver can find
boundaries. UDP messages are bounded and, if shortened, **marked** with
`…[NOVAFABRIC-TRUNCATED]` — a silently shortened audit record would read as
a complete one. Ship large CEF records over TCP or a unix stream socket.

**The endpoint must be local.** A non-loopback host is refused, not
warned about: ADR-0191 D3 scopes this to a local endpoint, and getting audit
data off the box remains your syslog daemon's job — it already owns the TLS,
retry and buffering that NovaFabric deliberately does not implement. There
are still no built-in senders to Splunk/Elastic/Sentinel (ADR-0191 D6).

Exit codes: `0` (streamed OK), `2` (bad parameters — absurd rotation config,
non-loopback syslog host, unreachable endpoint), `3` (chain verification
failed).

---

## Environment variables

| Variable | Default | Description |
| --- | --- | --- |
| `NOVAFABRIC_HOME` | `~/.novafabric` | Root directory for all NovaFabric data. Controls the default locations of the capsule spool, registry DB, audit log, and token file. Set this for Docker (`/data/nova`), multi-user, or non-default-home deployments. |
| `NOVAFABRIC_DB_PATH` | `~/.novafabric/registry.db` | Path to the SQLite registry database (registry and lineage index only) |
| `NOVAFABRIC_METADATA_DB_PATH` | `$NOVAFABRIC_HOME/metadata.db` | Path to the SQLite MetadataStore database — the runtime store and `nova db upgrade` (metadata track) |
| `OPENLINEAGE_URL` | — | HTTP endpoint for `nova lineage emit-openlineage` (and auto-emit at capture) |
| `OPENLINEAGE_FILE` | — | File path for `nova lineage emit-openlineage` (fallback if URL not set) |
| `NOVAFABRIC_CAPSULE_DIR` | `$NOVAFABRIC_HOME/capsules` | Capsule storage root; overrides the `NOVAFABRIC_HOME`-derived default for all commands |
| `NOVA_OBJECT_STORE_BACKEND` | `local-wal` | **Display only:** the `backend_type` label `nova serve` reports in `GET /api/storage/stats`. It selects no backend. The object-store backend for `nova backup`/`nova restore`/`nova rebuild-metadata-db` is `--backend` / `NOVA_OCS_BACKEND`. |
| `NOVA_OBJECT_STORE_PATH` | — | Display only: when set (or `NOVA_S3_BUCKET` is), `GET /api/storage/stats` reports the store as configured. It moves no data. |
| `NOVA_OCS_BACKEND` | — | Object-store backend for `nova backup create --profile manifest`, `nova restore` and `nova rebuild-metadata-db`: `s3`, `minio`, `ceph_rgw`, `azure_blob`, `gcs` (`local` is the in-memory test adapter). Same as their `--backend` flag. |
| `NOVA_S3_BUCKET` | `nova-capsules` | S3 bucket for the `nova storage` commands and the `nova serve` storage views. Setting it, or `NOVA_S3_ENDPOINT_URL`, makes those paths use S3. |
| `NOVA_S3_ENDPOINT_URL` | — | S3-compatible endpoint URL (e.g. `http://minio:9000` for MinIO). Defaults to AWS S3 when unset. |
| `NOVAFABRIC_MAX_STREAM_RECORDS` | `1000000` | **Works today.** Most records `nova replay`, `nova diff` and `nova diagnose` read from one record file (`model-calls.jsonl`, `tool-calls.jsonl` and the like). A longer file is refused whole with an error that names it (`nova diff` exits 2, "cannot compare"); it is never read in part. These commands hold every record in memory, so raise it only on a machine that has the memory. It is not a byte limit: a few very large records are not refused. |
| `NOVAFABRIC_SPAN_ID` | — | Root span id injected into the subprocess |
| `NOVAFABRIC_SUGGEST` | `1` | Set to `0` to disable the asset registration suggestion prompt after `nova capture`. |
| `NOVAFABRIC_COMMUNITY_HINT` | `1` | Set to `0` to hide the one-line pointer to GitHub Discussions that `nova capture` prints after the first capsule in a directory, and that `nova --version` prints to stderr. Shown only on an interactive terminal; it is plain text, never a network call. |
| `NOVAFABRIC_ENVIRONMENT` | — | Deployment-environment tag recorded on captured capsules as `deployment_environment` with `environment_source: env-var` (ADR-0126). Overridden by `nova capture --environment`; overrides the SDK `deployment_environment=` argument. Distinct from the `env.lock` technical environment. |
| `NOVAFABRIC_CAPTURE_WIRE_RESPONSES` | on | `off` (also `0`, `false`, `no`) stores no response bodies for generic wire calls — registry model hosts reached through `httpx`/`httpx2`, `requests` or `aiohttp` outside an SDK call (ADR-0324, **experimental**). By default `httpx` and `requests` bodies are stored at every capture level, like OpenAI responses; `aiohttp` bodies only at `NOVA_CAPTURE_LEVEL=forensic`, and `off` wins over that too. A value other than `on`/`1`/`true`/`yes` or `off`/`0`/`false`/`no` logs a warning and counts as `off`. With it off the records say why (`io.novafabric.response_not_recorded`) and a strict `nova replay` refuses them (`ModelSurfaceNotServable`). Read once, when a run starts. |
| `NOVAFABRIC_CAPTURE_STRICT` | off | Truthy (`1`/`true`/`yes`/`on`) makes a capture that would overlap another in the same process raise `ConcurrentCaptureRefused` instead of degrading to a scoped, contended capsule (ADR-0224 OQ-2; **works today**, opt-in). Equivalent to `install_all(..., strict=True)`. See [multi-agent capture](tutorials/multi-agent-capture.md#several-captures-in-one-process-scope-and-strict-mode). |
| `NOVAFABRIC_VARIANT` | — | ADR-0116 (**experimental**, record-only): id of the externally assigned A/B variant (arm), recorded verbatim as `variant.variant_id`. Must be set together with `NOVAFABRIC_VARIANT_EXPERIMENT` and `NOVAFABRIC_VARIANT_SOURCE` (an incomplete set warns and is ignored). Overridden by the `nova capture --experiment/--variant/--variant-source` flags; overrides the SDK `variant=` argument. |
| `NOVAFABRIC_VARIANT_EXPERIMENT` | — | ADR-0116: experiment id recorded verbatim as `variant.experiment_id`. |
| `NOVAFABRIC_VARIANT_SOURCE` | — | ADR-0116: the **external** system that assigned the arm (e.g. `launchdarkly`, `statsig`), recorded verbatim as `variant.assignment_source`. Never defaulted — NovaFabric never allocates variants. |
| `NOVAFABRIC_VARIANT_LABEL` | — | ADR-0116 (optional): human-readable arm name recorded verbatim as `variant.variant_label`. |
| `NOVAFABRIC_VARIANT_ASSIGNED_AT` | — | ADR-0116 (optional): RFC 3339 UTC timestamp of the external assignment, recorded verbatim as `variant.assigned_at`. Never substituted with the capture time; a malformed value warns and is dropped (the arm itself is still recorded). |
| `NOVAFABRIC_GLOBAL_RUN_ID` | — | Distributed-run contract: parent run ID injected by SlurmRunner/KubernetesRunner into worker subprocesses. |
| `NOVAFABRIC_PARENT_RUN_ID` | — | Distributed-run contract: direct parent run ID for child capsule linkage. |
| `NOVAFABRIC_RANK` | — | Distributed-run contract: MPI/DDP rank of this worker (integer, 0-based). A negative or non-integer value warns and is ignored. |
| `NOVAFABRIC_WORLD_SIZE` | — | Distributed-run contract: total number of workers in this distributed run. A value below 1 or a non-integer warns and is ignored; the scheduler's own variable (`SLURM_NTASKS`, `WORLD_SIZE`, …) is used instead when one is set. |
| `NOVAFABRIC_DISTRIBUTION_ROLE` | — | Distributed-run contract: `driver` or `worker`. |
| `NOVAFABRIC_FAIL_MODE` | `fail-open` | Distributed-run contract: `fail-open` or `fail-closed`. With `fail-closed` a parent capsule is marked `FAILED` when any child failed, that is, arrived with a status other than `COMPLETE`. The value is recorded in the parent's `capsule.json` and `ParentCapsuleTracker.finalize()` reads it from there unless the caller passes a fail mode. Each child counts once, by run id: a repeated arrival is not counted again. An unknown value warns and is treated as `fail-closed`. |
| `NOVAFABRIC_PENDING_PARENT_TIMEOUT` | `86400` | Distributed-run contract: seconds (float) a child may wait for its parent capsule before the link is treated as orphaned. Must be a positive finite number; NaN, infinity, zero, a negative or a non-numeric value warns and falls back to `86400`. |
| `NOVAFABRIC_INFERENCE_ENGINE` | — | Inference-determinism contract (recorded in `env.lock` `hardware.inference`): serving engine, e.g. `vllm`, `tgi`, `sglang`. Best-effort; omitted when unset. |
| `NOVAFABRIC_INFERENCE_ENGINE_VERSION` | — | Inference-determinism contract: serving-engine version string. |
| `NOVAFABRIC_INFERENCE_TP_SIZE` | — | Inference-determinism contract: tensor-parallel size (integer ≥ 1). |
| `NOVAFABRIC_INFERENCE_PP_SIZE` | — | Inference-determinism contract: pipeline-parallel size (integer ≥ 1). |
| `NOVAFABRIC_INFERENCE_DTYPE` | — | Inference-determinism contract: compute/storage dtype, e.g. `bfloat16`, `float16`, `fp8`. |
| `NOVAFABRIC_INFERENCE_BATCH_SIZE` | — | Inference-determinism contract: max/observed batch size (integer ≥ 1); batch invariance affects determinism. |
| `NOVAFABRIC_INFERENCE_ATTENTION_BACKEND` | — | Inference-determinism contract: attention backend identifier. |
| `NOVAFABRIC_INFERENCE_SEED` | — | Inference-determinism contract: inference RNG seed (integer). |
| `NOVAFABRIC_INFERENCE_DETERMINISTIC` | — | Inference-determinism contract: `1`/`true`/`yes`/`on` if the engine ran in a documented deterministic mode. |
| `NOVAFABRIC_POSTGRES_DSN` | — | Postgres DSN for `nova server start` (with `--backend postgres`), `nova doctor --check-storage`, `nova migrate-to-postgres`, `nova db upgrade` (postgres) and — as the fallback after `NOVA_DSN` — `nova backup create`/`nova restore`. Environment only: a `postgres_dsn` key in `server.yaml` is ignored. |
| `NOVA_DSN` | — | Postgres DSN for `nova backup create --profile pg` and `nova restore` only (checked before `NOVAFABRIC_POSTGRES_DSN`). The server does not read it. |
| `NOVAFABRIC_SERVER_HOST` | `127.0.0.1` | Bind address for `nova server start`. |
| `NOVAFABRIC_SERVER_PORT` | `7433` | TCP port for `nova server start`. |
| `NOVAFABRIC_SERVER_BACKEND` | `sqlite` | Storage backend for `nova server start`: `sqlite` or `postgres`. |
| `NOVAFABRIC_SERVER_DB_PATH` | `$NOVAFABRIC_HOME/registry.db` | SQLite DB path for `nova server start` when `NOVAFABRIC_SERVER_BACKEND=sqlite`. |
| `NOVAFABRIC_SERVER_REPLAYS_ALLOW_MOCKED` | off | Lets `POST /v0/replays` run `mocked` mode, which executes the capsule's recorded command on the server host under bubblewrap (refused where `bwrap` cannot start), where it can read the server's Python installation, system programs and libraries and its own job directories, not the rest of the host, and gets a fixed list of environment variables, not the server's environment; then needs the `admin` role. Also `replays.allow_mocked` in the server YAML (**experimental**). |
| *(OIDC)* | — | There are **no OIDC environment variables**: configure `oidc.issuer_url` and `oidc.audience` in the server YAML (`--config`). |
| `NOVA_OIDC_ISSUER`, `NOVA_OIDC_CLIENT_ID` | — | **Not OIDC configuration.** Read only to set the display-only `server_mode` field of `GET /v0/admin/roles` / `GET /api/admin/roles`. They neither enable OIDC nor (since L15) relax the last-admin guard. |
| `NOVAFABRIC_OFFLINE_KEY_PATH` | server: unset; `issue-token`: `$NOVAFABRIC_HOME/keys/offline-key.pem` | The offline-token keypair, named by either file: the private key (`issue-token`, service accounts) or its `.pub` (enough for the server to verify). A `.pub` path signs with its private sibling. **The server accepts offline tokens only when this is set** — unset, every offline token is rejected. Environment only (ignored in `server.yaml`). |
| `NOVA_ADMIN_TOKEN` | — | Bearer token with admin role, used by `nova server flush-jwks-cache` |
| `NOVAFABRIC_CLUSTER_ID` | — | Cluster identifier for collector and HPC hub binaries |
| `NOVAFABRIC_HUB_ADDRESS` | — | NATS hub address (e.g. `tls://hub:7422`, the leaf node listener of the shipped hub config) for HPC hub binary |
| `NOVASEAL_KMS_ENDPOINT` | — | NovaSeal KMS endpoint URL for collector batch signing |
| `NOVAFABRIC_KMS_LOCAL_WAL` | `0` | Set to `1` to use local dev key (dev only; never in production) |
| `NOVAFABRIC_ENV` | — | Set to `production` to block LocalWAL key usage |
| `NOVAFABRIC_SPOOL_BASE` | `/tmp/novafabric` | Base directory for per-job HPC spool (Slurm Prolog) |
| `NOVAFABRIC_SPOOL_DIR` | `$NOVAFABRIC_HOME/spool` | Local event spool drained by `novafabric-spool-forwarder`; written by `nova capture --emit-spool` (ADR-0092 slice C, experimental). Inside a sealed capsule it is skipped with a warning and the run goes on |
| `NOVAFABRIC_SPOOL_MAX_MB` | `256` | Byte bound (MiB, minimum 16) on the spool `nova capture --emit-spool` writes; full of unforwarded events → the new event is dropped, counted and logged, never blocking (experimental, see `--emit-spool`) |
| `NOVAFABRIC_SPOOL_STREAM` | `NOVA_EVIDENCE` | JetStream stream the spool forwarder publishes to (`novafabric-spool-forwarder --stream`) |
| `NOVAFABRIC_SPOOL_SUBJECT` | `nova.evidence` | JetStream subject prefix for the spool forwarder; per-run subject is `<prefix>.<run_id>` |
| `NOVAFABRIC_SPOOL_HUB_DOMAIN` | `nova-hub` | JetStream domain an acknowledgement must name before the spool forwarder drops the event (`--hub-domain`); empty turns the check off |
| `NOVAFABRIC_SPOOL_NATS_CA` | — | PEM file the spool forwarder verifies the NATS server's certificate against (`--nats-ca`); unset uses the system's CA certificates |
| `NOVA_LEAF_PASSWORD` | — | Password local clients give the NATS leaf node on a compute node, read by nats-server and required by the collector's leaf (at least 32 letters, digits, `-`, `_`, starting with a letter) |
| `NOVAFABRIC_SPOOL_CREATE_STREAM` | — | `1` makes the spool forwarder create its stream on the server it connects to, or add its subject to an existing one without changing its limits (`--create-stream`); never on a leaf node |
| `NOVA_BYPASS_NOTIFY_FILE` | — | Path to JSONL file for maker-checker bypass notifications; a failure is logged and audited (`seal.bypass.notify`), never blocking |
| `NOVA_BYPASS_NOTIFY_WEBHOOK` | — | HTTP(S) URL for maker-checker bypass webhook notifications (5 s total deadline); a failure is logged and audited (`seal.bypass.notify`), never blocking |
| `NOVA_EVENTS_LOG` | — | Path of the local append-only lifecycle-event log (`events.jsonl`); enables the file sink (ADR-0137, experimental) |
| `NOVA_EVENTS_WEBHOOK` | — | Lifecycle-event webhook URL(s), comma-separated; user-configured only, no default destination (ADR-0137, experimental) |
| `NOVA_EVENTS_COMMAND` | — | Local command that receives each lifecycle event as one JSON line on stdin; split into arguments like a POSIX shell, run without a shell; not passed to the command itself (ADR-0137, experimental) |
| `NOVA_EVENTS_MAX_RETRIES` | `2` | Bounded webhook and command retry count for lifecycle-event delivery, capped at 5 (ADR-0137) |
| `NOVA_EVENTS_TIMEOUT_S` | `5.0` | Per-request webhook timeout and per-run command timeout in seconds for lifecycle-event delivery; a command run is capped at 60 (ADR-0137) |
| `NOVA_EVENTS_SIGN_SECRET` | — | HMAC-SHA256 shared secret; enables lifecycle-event signing. Never written to config, the log, or any payload (ADR-0137) |
| `NOVA_EVENTS_SIGN_KEYID` | `default` | Key identifier recorded in the lifecycle-event `signature.keyid` (ADR-0137) |
| `NOVA_INTEGRATION` | `0` | Set to `1` to enable integration-gated tests (metadata scale, JanusGraph) (v0.24.0) |
| `NOVAFABRIC_HPC_STORAGE` | — | Set to `lustre` (with `LUSTRE_SPOOL_PATH`) for the Slurm Prolog/Epilog to put the per-job spool on Lustre; any other value is ignored by them. Neither the Go leaf node nor `deploy/hpc/leaf-node.conf.tmpl` keeps a JetStream store: events wait in the spool until the hub acknowledges them |
| `NOVAFABRIC_EPILOG_FLUSH_TIMEOUT` | `50` | Wall-clock seconds the Slurm Epilog's stream-info request may take. The whole epilog (this, the spool drain, up to 10 s more for a hung forwarder and 5 s for the leaf stop) must stay below Slurm's `EpilogTimeout` (or `PrologEpilogTimeout`): 105 s with the defaults |
| `NOVAFABRIC_EPILOG_DRAIN_TIMEOUT` | `40` | Wall-clock seconds the Epilog's spool drain may take; checked between passes, with a hard kill 10 s later (experimental) |
| `NOVAFABRIC_EPILOG_DRAIN_PASSES` | `100` | Most drain passes the Epilog makes (experimental) |
| `NOVAFABRIC_SPOOL_FORWARDER` | `novafabric-spool-forwarder` | Forwarder binary the Epilog runs to drain the spool (experimental) |
| `NOVA_NATS_URL` | — | NATS server URL for `NATSJetStreamConsumer` (Evidence Fabric Tier 2); e.g. `nats://nats:4222`. The bundled Compose stack's NATS asks clients on port 4222 for a password (its monitoring port 8222 does not): `nats://nova:<NOVA_NATS_PASSWORD>@localhost:4222`. Requires `pip install novafabric[nats]` (v0.29.0) |
| `NOVA_NATS_PASSWORD` | — | Read by the bundled Compose stack, not by `nova`: the password of the `nova` user of its NATS service (`prod` profile). `python3 scripts/compose_bootstrap.py` writes it into `deploy/docker/.env`; `docker compose` stops without it |
| `NOVA_NATS_STREAM` | `NOVA_EVIDENCE` | NATS JetStream stream name for the Evidence Fabric consumer and `nova collector rebuild`; matches the spool forwarder's default stream (v0.29.0). Changed in v0.110.0: the default was `nova-evidence` up to v0.109.0, see CHANGELOG `[0.110.0]` |
| `NOVA_NATS_SUBJECT` | `nova.evidence.>` | NATS subject filter for Evidence Fabric consumer (v0.29.0) |
| `NOVA_NATS_CONSUMER` | `nova-evidence-consumer` | NATS durable consumer name for Evidence Fabric consumer (v0.29.0) |
| `NOVA_NATS_MAX_DELIVER` | `10` | Deliveries of one event before the Evidence Fabric consumer dead-letters a failed ingest (`max_deliver_reached`) and terminates its redelivery; a positive integer, anything else fails the constructor. Set as `max_deliver` on a consumer it creates; an existing durable consumer is left unchanged and the bound is applied client-side (new in v0.111.0) |
| `NOVA_CLICKHOUSE_URL` | — | ClickHouse HTTP URL for `ClickHouseAccumulator` (Evidence Fabric Tier 2); e.g. `http://clickhouse:8123`. Requires `pip install novafabric[clickhouse]`. Also enables `nova cost report` (v0.29.0) |
| `NOVA_CLICKHOUSE_DB` | `nova` | ClickHouse database name used by `ClickHouseAccumulator` and `nova cost report`. |
| `NOVA_CLICKHOUSE_USER` | `default` | ClickHouse username for Evidence Fabric Tier 2 connection. |
| `NOVA_CLICKHOUSE_PASSWORD` | `` | ClickHouse password for Evidence Fabric Tier 2 connection. |
| `NOVA_COLLECTOR_TOKEN` | — | Token the Python cluster collector (`collector_app`, `POST /capsule`) requires in the `X-Nova-Token` header from every caller, loopback included; compared in constant time. **Unset = local mode:** only a loopback caller with a `localhost`/`127.0.0.1`/`[::1]` `Host` header and no proxy header (`Forwarded`, `X-Forwarded-For`, `X-Real-IP`) is served, everyone else gets `403`, and a warning is logged at startup. Set it before the collector is reachable from a network. |
| `NOVA_COLLECTOR_TENANT` | `default` | The tenant the collector's caller is authenticated as (the token, or the local-mode caller). Every ingested event is stored under it; a request `tenant_id` or event `tenant` naming another tenant is refused with `403`. One collector and token per tenant. |
| `NOVA_COLLECTOR_HEALTH_FILE` | — (then `$NOVAFABRIC_HOME/collector-health.json`, then `/tmp/novafabric-collector-health.json`) | Collector health-check file that `nova serve` reads for the dashboard's collector status; when set, it is tried first. **Nothing in NovaFabric writes this file** (the shipped collector binary does not): the dashboard shows a collector only when an external writer puts a JSON object with `spool_lag`, `signing_p99_ms`, `events_per_sec`, `last_heartbeat` and `version` there. `NOVA_COLLECTOR_METRICS_URL` is deprecated and ignored (it logs one warning per process; the collector exports no metrics endpoint). |
| `NOVA_CAP003_ENABLED` | `false` | Set to `true` to activate the dual-object-store erasure path (cap-003 compliance). Requires S3 GOVERNANCE Object Lock. |
| `NOVA_DLQ_DIR` | — | Directory for the dead-letter queue. When set, events that fail forwarding are written here instead of dropped. |
| `NOVA_LIBSPOOL_PATH` | — | Absolute path to `libspool.so` for the CFFI collector spool. Auto-discovered from `NOVA_LIBSPOOL_PATH`; falls back to the bundled .so. |
| `NOVAFABRIC_REPLAY_QUEUE_PATH` | — | JSON file holding the capsule's model-call records, read by the replay dispatcher inside the replayed process. Set automatically by `nova replay --mode mocked\|intervention`; not meant to be set by hand. |
| `NOVAFABRIC_REPLAY_TOOL_QUEUE_PATH` | — | JSON file holding the capsule's tool-call records; when set, the MCP tool dispatcher is installed (ADR-0300). Set automatically by `nova replay --mode mocked`. |
| `NOVAFABRIC_REPLAY_EVENTS_PATH` | — | JSON-lines event log the replay dispatchers append to (served, refused, divergences); read back by the engine for the replay result. Set automatically. |
| `NOVAFABRIC_REPLAY_OBSERVE_EVENTS_PATH`, `NOVAFABRIC_REPLAY_OBSERVER_ROLE` | — | Given to a Python child process of a mocked replay whose environment dropped the replay's variables (an MCP stdio server): where its observe-only bootstrap reports its connections, child processes and file writes, and its role. It serves nothing. Set automatically; **experimental** (ADR-0319). |
| `NOVAFABRIC_CAPTURE_OBSERVE_CAPSULE_DIR`, `NOVAFABRIC_CAPTURE_SITE_DIR` | — | Given by `nova capture` (local runner) to a Python child process whose environment dropped the capture's variables: the capsule its observe-only bootstrap hands its file writes to (for `file-effects.json`), and the bootstrap's site directory. It records no model or tool calls and no network events. Set automatically; **experimental** (ADR-0321 amendment). |
| `NOVAFABRIC_REPLAY_DIVERGENCE_POLICY` | `fail` | `fail` (raise and fail the replay on divergence) or `warn` (`--permissive`; intervention mode, which still refuses a model call with no recorded answer unless `--permissive`). Set automatically by `nova replay`. |
| `NOVAFABRIC_EVIDENCE_DIR` | `$NOVAFABRIC_HOME/evidence` | Override directory for compliance evidence bundles (cap-001/002/004/005). Used by `nova assure` and serve endpoints. A bundle is not written to it when it is inside a sealed capsule. |
| `NOVAFABRIC_TOOL_PERMISSION_DB_PATH` | — | SQLite path for the tool-permission policy DB. Defaults to in-memory when unset (permissions are not persisted across restarts). |
| `NOVAFABRIC_GAIA_OCI_IMAGE` | — | OCI image reference for the GAIA eval container. **Required to run the suite, no default:** NovaFabric publishes no eval image, so set this to an image you built or host. Unset, the run fails before Docker starts and names this variable (ADR-0308). |
| `NOVAFABRIC_GAIA_OCI_DIGEST` | — | `sha256:<64-hex>` digest that pins the GAIA image. **Required, no default.** Unset, the run fails before Docker starts and names this variable (ADR-0308). |
| `NOVAFABRIC_AGENTBENCH_OCI_IMAGE` | — | OCI image reference for the AgentBench eval container. **Required to run the suite, no default:** NovaFabric publishes no eval image, so set this to an image you built or host. Unset, the run fails before Docker starts and names this variable (ADR-0308). |
| `NOVAFABRIC_AGENTBENCH_OCI_DIGEST` | — | `sha256:<64-hex>` digest that pins the AgentBench image. **Required, no default.** Unset, the run fails before Docker starts and names this variable (ADR-0308). |
| `NOVAFABRIC_MMLU_OCI_IMAGE` | — | OCI image reference for the MMLU eval container. **Required to run the suite, no default:** NovaFabric publishes no eval image, so set this to an image you built or host. Unset, the run fails before Docker starts and names this variable (ADR-0308). |
| `NOVAFABRIC_MMLU_OCI_DIGEST` | — | `sha256:<64-hex>` digest that pins the MMLU image. **Required, no default.** Unset, the run fails before Docker starts and names this variable (ADR-0308). |
| `NOVAFABRIC_SWE_BENCH_OCI_IMAGE` | — | OCI image reference for the SWE-bench eval container. **Required to run the suite, no default:** NovaFabric publishes no eval image, so set this to an image you built or host. Unset, the run fails before Docker starts and names this variable (ADR-0308). |
| `NOVAFABRIC_SWE_BENCH_OCI_DIGEST` | — | `sha256:<64-hex>` digest that pins the SWE-bench image. **Required, no default.** Unset, the run fails before Docker starts and names this variable (ADR-0308). |
| `NOVAFABRIC_TRUTHFUL_QA_OCI_IMAGE` | — | OCI image reference for the TruthfulQA eval container. **Required to run the suite, no default:** NovaFabric publishes no eval image, so set this to an image you built or host. Unset, the run fails before Docker starts and names this variable (ADR-0308). |
| `NOVAFABRIC_TRUTHFUL_QA_OCI_DIGEST` | — | `sha256:<64-hex>` digest that pins the TruthfulQA image. **Required, no default.** Unset, the run fails before Docker starts and names this variable (ADR-0308). |

---

## Policy and governance (v0.8)

**When `opa` is not installed.** OPA is optional in local mode. With no `opa` on `PATH`
and no `NOVAFABRIC_POLICY_BUNDLE_PATH`, the built-in policy gates (`promote`,
`evidence_export`, `replay_mutating`) are disabled with a warning and allow — except
the gates that require an explicit allow (`promote direct` into `production`, protected
labels). Two cases now **fail closed** instead, because a policy was asked for:

- `NOVAFABRIC_POLICY_BUNDLE_PATH` is set: every gated action is refused (a recorded
  `policy.deny` naming the variable and the missing `opa`). Install OPA or unset the
  variable.
- A protected label has a `policy_ref`: a move that needs it stays pending
  (`… no policy engine is available (opa not found) — fail-closed`), just as when the
  referenced file cannot be read.

### nova policy test

Run the Rego unit test suite on the built-in policy bundle (requires `opa` installed).

```bash
nova policy test
nova policy test --bundle /path/to/custom-bundle
```

Options:
- `--bundle PATH` — override the default policy bundle path (also: `NOVAFABRIC_POLICY_BUNDLE_PATH` env var)

Returns exit code 0 if all tests pass, 1 if any test fails or `opa` is not found.

`opa` runs sandboxed, as everywhere in NovaFabric: it inherits no environment variable except a fixed `PATH`, and the Rego cannot call `opa.runtime`, `http.send` or `net.lookup_ip_addr` (they are removed from the capabilities `opa` runs with, and network access is denied). A test that relies on one of them fails to compile. An `opa` too old to report its capabilities (`opa capabilities --current`) is refused with exit code 1.

The built-in bundle ships reference gates including `promote_gate.rego`,
`regression_gate.rego` (v0.9), and `budget_gate.rego` — the **cost/energy budget
gate** ([ADR-0136](./decisions.md), *experimental*).

**Budget gate (`budget_gate.rego`, experimental).** Denies promotion when the
capsule's *already-recorded* cost/energy/token rollup exceeds declared ceilings —
a promotion gate over sealed evidence, never a live spend alert. The rollup is
assembled with `novafabric.policy.budget_block_from_capsule(capsule_dir)` (reads
`nova.cost` from `model-calls.jsonl`, `measured_joules` from
`energy-receipts.jsonl`, and `gen_ai.usage.*` token counts) and passed as
`input.resource.budget`; ceilings go in `input.context.budget_ceilings`
(`total_cost` / `cost_per_run` / `energy_kwh` / `tokens`). Missing evidence is
never treated as zero: absent ceilings or absent data pass with an explicit
"no data" reason (`skip_unmeasured`, the default), while
`input.context.missing_evidence: "require_measured"` fail-closes on a declared
ceiling with no recorded evidence. A ceiling the gate cannot read is denied: an unknown
name, a money ceiling without a string `currency` and numeric `amount`, a non-numeric
`energy_kwh`, a `tokens` ceiling without a numeric `limit` or with an unknown `field`, and a
`missing_evidence` value other than the two above. Unusable evidence is not skipped: a line that is not a
JSON object, or a negative, NaN or infinite quantity, makes the dimensions read from that
file unmeasured, because a sum without it could pass a ceiling it should fail. For the same
reason cost is unmeasured unless every logical model call records an amount and a currency,
tokens unless every logical model call records both an input and an output count, and energy
unless every receipt carries a figure. The capture hooks record `0`/`0` tokens when a provider
reports no usage: without a `nova.usage` count, such a call leaves tokens unmeasured, as does a cut stream or
`input_tokens` with no output count.
`total_tokens` also counts Anthropic cache reads and writes and a larger provider total in
`nova.usage`; `input_tokens` and `output_tokens` are the recorded scalars. Linked
files are not followed. The spec is in the maintainers' internal design notes (not published).
The `nova policy budget set|list|show` authoring commands and the budget-gate
verdict record are **future design** (ADR-0136 P2/P3) — not yet implemented.

**`unsafe_skips` in the promotion gate.** The `promote` gate's input carries
`input.resource.unsafe_skips`: the number of `unsafe_skips` entries in the redaction proofs of
the capsules recorded as consuming `name@version` (a run records that with
`record_asset_consumption()`, and `nova capture` indexes it). It is `null` when the count cannot
be determined: no consuming capsule is recorded, one is not in the capsule directory
(`NOVAFABRIC_CAPSULE_DIR`), or its `redaction-proof.json` is missing or unreadable. The built-in
`promote_gate.rego` requires `0`, so with OPA installed it refuses both a non-zero count and
`null`, and the refusal says why. `--force` overrides this refusal where a command has it;
`nova promote approve` does not. A custom policy must test for `null` itself: in Rego,
`null < 1` is true. Without OPA nothing changes. Releases up to v0.110.0 always sent `0`.

**Environment-conditioned gates (experimental, ADR-0126 P3).** The evidence-export
gate's input carries the capsule's recorded deployment environment as
`input.resource.deployment_environment` (the value of `nova capture --environment` /
`NOVAFABRIC_ENVIRONMENT`, verbatim; `null` when none was recorded — never inferred), so a
custom policy can apply production-only requirements. For a set of capsules the policy is asked
once per distinct environment in the set, and any refusal refuses the export.

The same input carries `input.resource.unsafe_skips`, the number of `unsafe_skips` entries in the
redaction proofs being exported, and `input.resource.unsafe_skips_waived`, `true` when
`--allow-unsafe-skips` was passed. A redaction proof the seal does not cover counts as one skip.
The built-in `evidence_export.rego` accepts a waived count. A
custom policy that requires `unsafe_skips == 0` refuses the export even with the flag
(`nova export-evidence` exits 1); the production-only rule below does that. Releases up to
v0.110.0 reported `0` to the policy for a waived export.

For such an uncovered proof `input.resource.redaction_proof_present` is `false`, with or without
the flag, and `input.resource.redaction_proof_uncovered` is `true`. The built-in policy still
accepts it under `--allow-unsafe-skips`; a custom policy that requires a proof to be present
refuses it.

```rego
allow if {
    input.resource.deployment_environment == "production"
    input.resource.redaction_proof_present == true
    input.resource.unsafe_skips == 0
}
```

Asset-scoped gates (promotion, protected labels) carry `null`. The mutating-replay gate
(`replay_mutating`, evaluated when a replay flag permits writes) carries the replayed
capsule's recorded value the same way. No built-in gate conditions on it.

---

### nova policy explain \<decision-id\>

Replay a past policy decision from the audit log, showing the event type, actor, resource, and details.

```bash
nova policy explain 3f8a1b2c-...
```

- `--audit-log PATH` — audit log to read (default: the hash-chained audit log —
  `$NOVAFABRIC_AUDIT_LOG_PATH`, else `$XDG_DATA_HOME/novafabric/audit.jsonl`, else
  `~/.local/share/novafabric/audit.jsonl`)

Exit codes: `0` (decision printed), `1` (decision id not in the log, or the log is missing, is
not a file, or holds a line that is not an audit entry — a log problem is named on stderr and
never reported as a missing decision; nothing is created).

The dashboard Policy Explain panel auto-completes decision IDs via
`GET /api/policy/recent-decisions?limit=50` (serve REST API), which returns up to 50
recent IDs from `~/.novafabric/dashboard-audit.jsonl` in most-recent-first order.

---

### nova policy list

List Rego policy files in the built-in bundle and any signed promotion policies stored in the PolicyStore.

```bash
nova policy list
nova policy list --namespace staging
nova policy list --bundle /path/to/custom-bundle
nova policy list --db ~/.local/share/novafabric/merkle.db   # a store signed before the default changed
```

Options:
- `--bundle PATH` — Rego bundle directory to scan (default: built-in bundle; also: `NOVAFABRIC_POLICY_BUNDLE_PATH`)
- `--db PATH` — PolicyStore SQLite DB path (default: the NovaSeal Merkle log — `NOVAFABRIC_SEAL_DB_PATH`, then `merkle_db` in `novaseal.yaml`, then `$NOVAFABRIC_HOME/novaseal-merkle.db`, the store `nova policy sign` writes and the dashboard reads; up to v0.106.0 the default was `$NOVAFABRIC_HOME/promote/policy.db`, falling back to `~/.local/share/novafabric/merkle.db` — the command names that old file when it holds a store and the default does not)
- `--namespace / -n TEXT` — filter signed policies to this namespace (default: show all namespaces)

Output has two sections:

1. **Rego Bundle** — table of `.rego` files with file name (relative to bundle root) and size.
2. **Signed Promotion Policies** — table of stored policy versions with version number, namespace, and creation timestamp. If no DB exists yet, a note is printed and the command exits cleanly.

---

### nova approve \<name@version\>

Approve an asset that is in the `pending_approval` lifecycle state, recording the approver and note in the audit log.

```bash
nova approve my-model@v2
nova approve my-model@v2 --approver alice --note "Reviewed eval results"
```

Options:
- `--approver TEXT` — name or ID of the approver (default: current OS user)
- `--note TEXT` — optional approval note recorded in the audit log

Exits with code 1 if the asset is not found or not in `pending_approval` state.

---

### nova hold create \<registry\>

Place a legal hold on a registry, suspending all capsule deletion (ADR-0031).

```bash
nova hold create my-registry --reason "SEC examination 2026-Q2"
nova hold create my-registry --reason "SEC examination 2026-Q2" --duration-days 365
```

Options:
- `--reason TEXT` — required; reason for the hold (recorded in audit log)
- `--duration-days N` — hold duration in days; omit for indefinite hold

Holds are stored in **one store shared with the `/api/holds` routes**:
`$NOVAFABRIC_HOME/registries/<registry>/holds.jsonl` (append-only; release stamps
`released_at`). A hold placed here therefore blocks `nova retention`, `nova capsule delete`,
`nova export-retention` and the server/dashboard delete routes alike, and one placed through
the dashboard or API blocks this CLI. Holds written before this store existed — at
`./.novafabric/registries/<registry>/holds.jsonl` under the working directory, or by
`nova serve` beside its capsule base (`<capsule-dir>/../registries/`) — are still read by
every deletion gate and can still be listed and released; nothing is moved. The registry
name must be a single path component (no `/`, `\` or `..`; exit 1 otherwise).

---

### nova hold list \<registry\>

List active (unreleased) legal holds on a registry, from every hold location (CLI- and
API-placed). An unreadable ledger line is listed as an active `__corrupt__:<registry>` hold.
Hold ids, reasons and dates are printed exactly as the ledger stores them, square brackets
included.

```bash
nova hold list my-registry
```

---

### nova hold release \<hold-id\>

Release a legal hold by ID, wherever it is stored (including holds placed through the API).
Records the release in the audit log.

```bash
nova hold release hold-a1b2c3d4
```

Exits with code 1 if the hold ID is not found or already released.

---

### nova capsule delete \<capsule-id\>

Delete a capsule: removes the capsule directory and its runs-cache index rows through the
same governed core as `DELETE /v0/capsules/{run_id}` and the dashboard delete route
(ADR-0206), and reports success only once the capsule is actually gone. A delete that fails
keeps the capsule together with its lineage, metadata-store and query-cache rows (works today);
run the command again once the cause is fixed. Ctrl-C puts the capsule back the same way, and
after a killed process the command finds the capsule where the delete left it and starts over.

The command also removes the run's lineage, local metadata-store and query-cache rows, then
runs `VACUUM` on those SQLite databases so deleted text does not stay on free pages.

**What is not erased** (experimental). This command and `nova retention apply` do not clear:

- **A PostgreSQL metadata store.** With `NOVAFABRIC_METADATA_BACKEND=postgres` in the
  command's environment, the command names it, records `not_erased` in the audit log and
  exits **4**: deleted, but the erasure is incomplete. Delete the run's rows from `runs`,
  `capsules` and `signatures` yourself. A host without that setting cannot tell that a
  server elsewhere indexed the run, and exits 0.
- **Non-SQLite lineage backends** (PostgreSQL, Apache AGE, JanusGraph, KuzuDB). No `nova`
  command writes a run to them; if your own code did, remove it there. This is not detected.

The server and dashboard delete routes do not run this cleanup: they leave the run's local
lineage and query-cache rows. The `/v0` routes delete the calling tenant's metadata-store
rows; the dashboard route leaves metadata-store rows too.

```bash
nova capsule delete cap-01JXXXXX --registry my-registry
nova capsule delete cap-01JXXXXX --registry my-registry --age-days 1826
nova capsule delete cap-01JXXXXX --registry my-registry --force
```

Options:
- `--registry TEXT` — required; the registry whose retention policy applies
- `--age-days N` — age of the capsule in days (used for retention window check; default: 0).
  The value is asserted by the caller, not measured: the `capsule.delete` audit entry records
  it as `age_days` with `age_source: "user"` (`"default"` when omitted), next to
  `computed_age_days`, the whole days since the manifest's `created_at` (`null` when the
  manifest is absent, unreadable, undated or dated in the future)
- `--force` — skip the retention-window check **only** (holds, WORM, seals,
  `deletion_mode: prohibited` and unreadable WORM or policy files still refuse)
- `--capsule-dir PATH` — capsule store (default: `NOVAFABRIC_CAPSULE_DIR`, else
  `$NOVAFABRIC_HOME/capsules`)

Deletion is refused (exit 1, nothing reported or audited as deleted) when:
- any legal hold is active — in **any** registry, `--force` included (holds are
  registry-global, as on the server delete routes; a damaged ledger counts as a hold)
- an unexpired WORM lock or a NovaSeal seal protects the capsule
  (`NOVAFABRIC_ALLOW_SEALED_DELETE=1` lifts the seal refusal only)
- a configured `worm.db` cannot be read (`worm_state_unavailable`; see below)
- a retention policy sets `deletion_mode: prohibited`, or a policy file cannot be read
  (`retention_policy_unavailable`)
- the capsule is within a policy's retention window (unless `--force`)
- the capsule does not exist

Retention policies are read from `$NOVAFABRIC_HOME/registries/<registry>/retention-policy.yaml`,
the legacy `./.novafabric/registries/<registry>/retention-policy.yaml` and the capsule store's
`../registries/<registry>/retention-policy.yaml`; every file found applies. A policy entry
that cannot be read — malformed YAML, permission denied, a dangling symbolic link, a
directory, a FIFO or device, or a file over 1 MiB — refuses with
`retention_policy_unavailable` (fail closed) without waiting on it. A refusal by a hold,
WORM lock, unreadable WORM state or seal is recorded as a `run.index_delete_refused` audit
event. After the capsule is gone, a `capsule.delete` entry is appended to the hash-chained
audit log.

**WORM state (fail closed).** The delete checks every `worm.db` of **every** registry in the
same three locations (`$NOVAFABRIC_HOME/registries/*/`, `./.novafabric/registries/*/` and the
capsule store's `../registries/*/`), the same files `nova retention` reads. What happens:

| On disk | Result |
|---|---|
| No `worm.db` in any location | No local WORM is configured; WORM does not block the delete |
| A readable `worm.db` with an unexpired lock for the capsule | Refused, `worm_hold` |
| A readable `worm.db` whose row for the capsule carries a legal hold (`LocalWormAdapter.lock`), whatever its retention date | Refused, `worm_hold` (`locked_until` reads `9999-12-31T23:59:59.999999+00:00`: a hold has no expiry) |
| A `worm.db` entry that cannot be read: not SQLite, empty, no `worm_capsules` table, a `locked_until` that does not parse, a directory, a dangling symbolic link, permission denied, or locked by another writer for 2 s | Refused, `worm_state_unavailable`; nothing is deleted. There is no override (`--force` included) |
| A registry directory, a whole `registries` location, or a folder above it (such as `$NOVAFABRIC_HOME`) that is a symbolic link which does not resolve, for example to unmounted storage | Refused. Holds are checked first, so `nova capsule delete` and the delete routes refuse as an active legal hold `__corrupt__:<registry>` (`__corrupt__:*` when the whole location is unreachable); `nova retention` refuses with `retention_policy_unavailable`; a WORM-only check reports `worm_state_unavailable` naming the link. Releases up to this one read such a registry as absent, so its holds and locks did not apply |

A damaged `worm.db` therefore blocks every delete until it is repaired or restored; see
[Backup & Restore — unreadable WORM or retention-policy files](ops/backup-restore.md#unreadable-worm-or-retention-policy-files).
The check reads `worm.db` read-only and never repairs it. The local WORM adapter is
dev/test-only (ADR-0031): this guards against a damaged or misplaced file, not against an
administrator who edits it. Before this change an unreadable `worm.db` was skipped with a
warning, and a truncated one was silently recreated empty, so the delete went ahead.

Before this release the command printed "Deleted capsule", exited 0 and audited
`capsule.delete` without removing anything, and `--force` also skipped the hold check.

### nova capsule import-temporal \<source\> (experimental)

Turns an exported [Temporal event history](https://docs.temporal.io/workflow-execution/event)
JSON file into a Run Capsule, offline. It reads the file only: it does not contact a Temporal
service, and nothing is executed or replayed.

```bash
temporal workflow show --workflow-id <id> --output json > history.json
nova capsule import-temporal history.json
nova capsule import-temporal history.json --capsule-dir ./capsules
```

| In the history | In the capsule |
|---|---|
| Each scheduled activity | One record in `tool-calls.jsonl`; `retries` is the attempt number minus one |
| Payloads and failure messages | A keyed digest and size. Values are stored only at `NOVA_CAPTURE_LEVEL=forensic` or `air_gapped`, and payloads only when they are `json/plain`, `json/protobuf` or `binary/null`. Stack traces are never stored |
| Activity with no outcome event | `error`, type `TemporalOutcomeUnknown`: its effect may or may not have happened |
| Failed, timed-out or unfinished workflow, continue-as-new, missing event ids | The run `status`, with codes in `metadata["temporal.status_reasons"]` |
| Child workflows, local-activity markers, Nexus operations, external signals and cancellations | Counted in `metadata["temporal.operations_not_imported"]`, not imported; the run is never `success` |

Workflow type, activity type, activity id and task queue names are stored as they are. Headers,
memo, search attributes and worker identities are never read. The history holds only the last
attempt of an activity, so earlier attempts are a count. The capsule is `capture_mode: manual`
with `capture_level: imported-temporal-history`, is not re-executable, and is sealed only when a
signing profile exists. A seal shows that the capsule did not change after import, not that the
history was true.

The file is refused (exit code 2, no capsule) when it is over 64 MiB or 51,200 events, is not
JSON, repeats a key or an event id, or records two outcomes for one activity.

Restate and DBOS journals are **planned**, not supported.

---

## Retention scheduler (ADR-0134)

**Experimental.** Applies the [ADR-0031](./decisions.md) retention
windows *over time*: a WORM-aware, crypto-shred-integrated, audited sweep.
Bindings live in a new **optional** `bindings:` block inside the existing
`$NOVAFABRIC_HOME/registries/<registry>/retention-policy.yaml`
(schema: `schemas/retention-binding.schema.json`); a registry with no bindings
is swept for nothing. NovaFabric embeds **no daemon** — run the sweep manually
or wire `nova retention apply --yes` into `cron`/`systemd`.

**Where the per-registry files are read (works today).** `retention-policy.yaml` and
`worm.db` are resolved like the legal-hold store, independent of the working directory:

- **Bindings and sweep switches** come from `$NOVAFABRIC_HOME/registries/<registry>/retention-policy.yaml`.
  When only the legacy `./.novafabric/registries/<registry>/retention-policy.yaml` exists
  under the working directory, it is still read, and a warning on stderr names it and the
  path to move it to. When both exist, the `$NOVAFABRIC_HOME` copy wins and the shadowed
  legacy copy is reported the same way. A new policy belongs under `$NOVAFABRIC_HOME/registries/`.
- **`deletion_mode`** — `prohibited` in *any* copy found (the two locations above plus the
  swept capsule base's `<capsule-dir>/../registries/<registry>/`) holds every `purge`
  (`deletion_prohibited`), as `nova capsule delete` does.
- **WORM locks** — without `--worm-db`, every `worm.db` found in those locations is read (a
  legacy copy with a warning), and a lock in any of them holds the item. `--worm-db PATH`
  reads only that file, and the file must exist.
- **Fail closed** — a `worm.db` entry that cannot be read (the cases listed under
  [`nova capsule delete`](#nova-capsule-delete-capsule-id)), a `--worm-db` path that does not
  exist, or a `retention-policy.yaml` copy that cannot be read or validated (a FIFO, device or
  file over 1 MiB included, which is refused without waiting on it) stops `plan`,
  `apply`, `status` and `explain` with exit 1 before anything is acted on, naming the file and
  the code (`worm_state_unavailable` or `retention_policy_unavailable`). No `worm.db` anywhere
  means no local WORM is configured, and the sweep runs as before.
- **Unknown keys** — a top-level key that is not a policy field (`version`, `registry`,
  `jurisdiction`, `retention_days`, `deletion_mode`, `legal_hold_ids`), `bindings` or
  `include_capture_capsules` (a misspelling such as `deletion_mod:`) makes the policy
  unreadable, so deletion is refused.

Releases before 2026-10-23 read both files relative to the working directory only, so a
`cron` or container sweep started elsewhere found no bindings and no WORM database.

```yaml
# retention-policy.yaml (ADR-0031 fields unchanged; bindings are additive)
include_capture_capsules: true   # optional, default false — see "Which capsules are swept"
bindings:
  - id: mifid-trade-5y
    match: {tag: trade-record, deployment_environment: production}
    window: P1825D          # ISO-8601 duration from capsule created_at, or YYYY-MM-DD
    action: purge           # expire-metadata | purge | crypto-shred
  - id: gdpr-subject-pii
    match: {age: P180D}
    window: P180D
    action: crypto-shred    # experimental — see below
```

Years and months are calendar years and months: the item is due at the same day and time
that many months later, or once that month has ended when it has no such day (31 January
plus `P1M` is due on 1 March). Weeks, days and times are added after them. Releases up to
now counted 30 days a month and 365 a year, which could purge a few days early; a window
spanning February can now fall due up to two days sooner than under that rule.
An item whose due date would fall
after year 9999 (a "keep forever" window such as `P10000Y`, or a manifest `created_at` far in
the future) is never due. A duration longer than 999,999,999 days is refused as a malformed
binding.

**Which capsules are swept.** The sweep enumerates both manifest formats under the capsule
directory: `<run>/capsule.json` (the legacy `CapsuleWriter` format) and `<run>/capsule.yaml`
(what `nova capture` and the framework adapters write; a directory holding both is treated as
`capsule.json`). `plan`, `apply --dry-run`, `status` and `explain` always show the
`capsule.yaml` ("capture") capsules and what would happen to them. **`apply` acts on capture
capsules only when the policy sets `include_capture_capsules: true`** (optional, default
`false`). Earlier versions never enumerated `capsule.yaml`, so this opt-in keeps an existing
`cron` sweep from suddenly deleting capsules it never touched before. Without it, `plan` and
`apply` print how many capture capsules are excluded and how to include them, and `--json`
output carries a `capture_capsules` block (`included`, `enumerated`, `excluded` — previewed as
they would be swept — and `notice`). Excluded capsules are not swept, so they leave no audit
entry. Holds, WORM locks and the apply-time re-check apply to capture capsules exactly as to
`capsule.json` capsules. Any other value than `true`/`false` is refused (exit 1).

**`crypto-shred` (experimental).** It destroys the data subject's DEK (ADR-0069). The subject
comes from `metadata.pii_subject_id` when a manifest names it, otherwise from the capsule's
`redaction_manifest.json`: `nova capture --pii-subject <id>` records the subject's HMAC
there (never the raw id) for every span it encrypted, and `apply` resolves that HMAC to a live
DEK in `$NOVAFABRIC_HOME/dek.db` with `NOVA_PII_PEPPER`. So for capsules captured with
`--pii-subject` the action is a **real crypto-shred** (verified end to end by
`tests/retention/test_crypto_shred_current_limits.py`): the key is destroyed, an
`ErasureReceipt` is written to `$NOVAFABRIC_HOME/evidence/erasure/<run>.receipt.json`, and
the Python envelope reader (`novafabric.pii.envelope`) shows `[erased]`; the CLI, API and
dashboard show the stored token, which can no longer be opened. Know before you enable it:

- The DEK is **per subject, not per capsule**: destroying it makes the subject's PII
  unreadable in *every* capsule captured with that `--pii-subject`. So `apply` destroys it
  only when **every** capsule carrying the subject is itself due for crypto-shred in the same
  sweep. If any sibling is WORM-locked, legal-held, not yet due, or under no crypto-shred
  binding, the due capsule is `skipped` with reason `subject_in_retained_capsule: <ids>` and
  the key is kept. When all are due, the first records `applied` and the rest
  `already_shredded` with its receipt. Releases up to v0.107.0 shredded anyway, erasing a
  WORM-held capsule's PII the same plan reported as held.
- `apply` needs `NOVA_PII_PEPPER` in its environment (for example in the cron job). Without
  it the item is recorded `skipped` (`pii_pepper_unavailable`) and no key is touched. If no
  live DEK matches — a different pepper or `dek.db`, or a subject already erased with
  `nova pii erase` — it is `skipped` (`pii_subject_unresolved`); a capsule this sweep already
  shredded records `applied` (`already_shredded`).
- **Unknown subjects fail closed.** "Cannot read which subjects" is never treated as "no
  subject" (subjects, and their keys, exist only in capsules captured with `--pii-subject`). A capsule whose `redaction_manifest.json` is present but unusable (a symbolic
  link, a FIFO or device, over 32 MiB, not UTF-8, not JSON, or not `{"entries": [...]}`) is
  recorded `skipped` with reason `redaction_manifest_unreadable`. No key is destroyed and
  no erasure is claimed, even when the manifest also names `metadata.pii_subject_id`.
  When the capsule directory holds a capsule whose `capsule.json`/`capsule.yaml` cannot be
  read, or a sibling that is not due for crypto-shred and has an unusable
  `redaction_manifest.json`, every crypto-shred that would destroy a key in that sweep is
  `skipped` with reason `inventory_incomplete: <capsules>`. Those capsules could carry the
  same subject. A linked run directory (a symbolic link in place of `<run_id>/`) is never
  followed and counts as such a capsule. The reason names the first 20 capsules, then
  `… and N more`; `--json` lists every one under `unknown_subjects`. Repair or remove the
  named capsules and re-run. `plan`, `apply --dry-run` and `status` show the same
  refusals, from the same check. Other actions are unaffected,
  and the unreadable capsules are never acted on. Releases up to v0.110.0 recorded the first
  case as `applied` / `no_dek` while the key stayed live, and in the second case could
  destroy a key that a WORM-locked or held sibling still needed.
- A capsule captured without `--pii-subject` has no subject: it records `applied` with
  reason `no_dek` and no key is destroyed. A truly absent `redaction_manifest.json` means
  no subject. Only PII captured with `--pii-subject` is
  ciphertext (ADR-0314); see [`nova pii erase`](#nova-pii-erase-subject_id) for the
  subject-driven path.

Matching reads capsule manifests under the capsule directory:
`metadata.tags` (comma-separated), `deployment_environment` (`metadata.deployment_environment`
in `capsule.json`; the top-level field `nova capture` writes in `capsule.yaml`), and `alias`
(matched by the `asset` predicate, glob allowed). `nova capture` writes no tags, so bind
capture capsules by `age`, `deployment_environment` or `asset`.

Safety invariants (fixed, not configurable): a **WORM/legal hold always wins**
— a WORM-retained capsule is never purged or shredded before its `locked_until`
(recorded `skipped: worm_hold`), and an active legal hold on the registry — placed with
`nova hold` **or** through `POST /api/holds`, read from the shared hold store — holds every
item (`legal_hold_active`), and a hold on **any** registry holds every `purge`; `purge` is refused under
`deletion_mode: prohibited`; a `purge` of a capsule younger than the policy's `retention_days`
(the longest of the copies found) is held (`retention_window`), as `nova capsule delete` refuses
it; any matching binding with `legal_hold: true` holds the item, whatever its order or window; a
purge removes the capsule's runs-cache, content-search, lineage, local metadata-store and
query-cache rows before its files (if that fails, the capsule is kept and recorded `error`), then
runs `VACUUM` once on those SQLite databases so deleted text does not stay on free pages (time and
free disk grow with their size; a database that cannot be scrubbed is named on stderr; a
PostgreSQL metadata store and non-SQLite lineage backends are not covered, see
[what is not erased](#nova-capsule-delete-capsule-id), and with a PostgreSQL store configured
`apply` adds `not_erased` to each purge record and exits 4; `nova capsule
delete` does the same cleanup, the server delete routes do not); a crypto-shred inside the Art.17(3)(b) window is
`deferred`. Every decision — including every skip — appends one hash-chained
`retention.action` audit entry (`schemas/retention-action-record.schema.json`):
deletion is itself evidence.

### nova retention plan

Dry-run (the default posture): list what WOULD be affected. Touches nothing,
writes no audit records, and uses the identical due-computation code path as
`apply`. Capture capsules (`capsule.yaml`) that `apply` will not act on are listed in a
separate table (and under `capture_capsules.excluded` with `--json`).
A crypto-shred that `apply` would refuse because a capsule's subjects (which exist only in
capsules captured with `--pii-subject`) are unknown is shown
`skipped` with `apply`'s reason (`redaction_manifest_unreadable` or
`inventory_incomplete: <capsules>`), not as due. A preview cannot resolve subjects without
`dek.db`, so a refused item that `apply` would record `pii_pepper_unavailable`,
`pii_subject_unresolved` or `already_shredded` is shown with the inventory reason instead;
either way no key is destroyed. `--json` adds `unknown_subjects`: every capsule that could
not be read (`unreadable_capsules`) and every capsule with an unusable
`redaction_manifest.json` (`redaction_manifest_unreadable`).

```bash
nova retention plan --registry my-registry
nova retention plan --registry my-registry --json
```

Options: `--registry / -r`, `--capsule-dir`, `--worm-db`, `--action` and `--json`, as for
`apply` below.

### nova retention apply

Apply due retention actions. Confirm-gated: prompts unless `--yes` (or
`--dry-run`). Idempotent and fail-safe — re-runs are no-ops; a per-item
failure is recorded `error` and the sweep continues. Acts on capture capsules
(`capsule.yaml`) only with `include_capture_capsules: true` in the policy; otherwise it
prints how many it excluded.

Holds are re-read **immediately before every action**, not only while planning: a legal
hold or WORM lock placed while the confirmation prompt waits, or during the sweep, still wins
(recorded `skipped` with `legal_hold_active: <ids>` or `worm_hold`). The re-check also finds
`worm.db` files again, so one that was emptied, replaced or became unreadable after planning
skips the item as `worm_state_unavailable: <path>: <reason>`. Before a `purge`, every
`retention-policy.yaml` copy is found and read again too: `deletion_mode: prohibited` set since
planning, in any copy, skips the item as `deletion_prohibited`, and a copy that became unreadable
or invalid skips it as `retention_policy_unavailable: <path>: <error type>` (a policy location
that cannot be listed: `retention_policy_unavailable: <path>: cannot be examined: <error>`). If
the re-check itself fails
in any other way, the item is `skipped` (`hold_check_failed`). A `crypto-shred` that the DEK store
refuses under a hold is recorded `skipped` (`legal_hold_active`), never `applied`, so a later
`nova restore` does not replay it.

Every check keys on the capsule **directory name**, which is the item id in the output and
the audit log. A capsule whose manifest `run_id` names another run is never acted on
(`skipped`, `identity_mismatch: …`): the WORM lock lookup and the deletion would otherwise
disagree about which capsule it is. A `purge` skips a NovaSeal-sealed capsule (one with a
`.seal/` directory, the same check `nova capsule delete` makes) with reason
`sealed_capsule`, re-checked right before the deletion. With `--include-sealed` it is
purged, and its audit record keeps `seal_root_digest`: the `sha256:` digest of the DSSE
payload of `.seal/manifest.dsse`. A sealed capsule whose envelope cannot be read is
`skipped` (`seal_root_digest_unavailable`), never deleted without that digest.

```bash
nova retention apply --registry my-registry --dry-run          # preview
nova retention apply --registry my-registry --yes              # cron/CI
nova retention apply -r my-registry --action crypto-shred --limit 100 --yes
nova retention apply -r my-registry --action purge --include-sealed --dry-run
```

Options:
- `--dry-run` — preview only (identical planner, no action, no audit entries); shows the
  crypto-shred refusals `apply` would make, as `nova retention plan` does
- `--yes / -y` — skip the confirmation prompt (for cron/CI)
- `--capsule-dir PATH` — capsule directory to sweep (default: where `nova capture` writes — `$NOVAFABRIC_CAPSULE_DIR`, else `$NOVAFABRIC_HOME/capsules`; before 2026-10-23 the env var was ignored, so a Docker-layout sweep scanned an empty directory)
- `--worm-db PATH` — local WORM adapter DB consulted for `locked_until`
  (default: every `worm.db` found — `$NOVAFABRIC_HOME/registries/<registry>/worm.db`, the
  legacy `./.novafabric/registries/<registry>/worm.db` (read with a warning) and the swept
  capsule base's `../registries/<registry>/worm.db`; a lock in any of them holds, and one
  that cannot be read refuses the sweep — see
  [where the per-registry files are read](#retention-scheduler-adr-0134)). A `--worm-db`
  path that does not exist refuses with `worm_state_unavailable`
- `--action NAME` — only consider bindings with this action
- `--limit N` — bound the number of applied actions per pass (the rest carries over)
- `--principal TEXT` — acting identity recorded in evidence entries (default: `cli-user`)
- `--retention-months N` — Art.17(3)(b) minimum window for crypto-shred (default: `NOVA_AI_ACT_RETENTION_MONTHS`, else 6; an unreadable value stops a run that would shred). The shred applies to PII captured with `--pii-subject`
- `--include-sealed` — let a `purge` delete NovaSeal-sealed capsules (default: skipped,
  `sealed_capsule`); each record then carries `seal_root_digest`
- `--json` — machine-readable output

### nova retention status

Read-only: per binding, how many items are due now, how many are held
(WORM/legal), and the next due date — counting only what `apply` acts on. Without
`include_capture_capsules: true`, an `excluded` column (`excluded_capture_capsules` in
`--json`, plus top-level `include_capture_capsules` and `capture_capsules_enumerated`) counts
the capture capsules each binding matches that `apply` will not touch. When a due
crypto-shred would be refused because a capsule's subjects are unknown, a `refused` column
(`due_now_refused` in `--json`) counts those items within `due now`; `--json` also carries
`unknown_subjects`, as for `plan`.

```bash
nova retention status --registry my-registry --json
```

Options: `--registry / -r`, `--capsule-dir`, `--worm-db` and `--json`, as for `apply`.

### nova retention explain \<capsule-id\>

Read-only: which bindings match this capsule, its computed due date, and its
current hold state. `--json` adds `manifest` (`capsule.json` or `capsule.yaml`) and
`swept_by_apply` (false for a capture capsule without the opt-in).

```bash
nova retention explain cap-01JXXXXX --registry my-registry
```

Options: `--registry / -r`, `--capsule-dir`, `--worm-db` and `--json`, as for `apply`.

---

## Local dashboard (experimental, v0.7)

### nova serve --experimental

Start the experimental local dashboard. Read-only browsing of capsules, registry, and lineage; Layer-B compute-only mutations (register, eval, promote, forensic replay, redact, export evidence). Per [ADR-0027](./decisions.md).

**v0.11 additions** — the following dashboard capabilities are now available in `nova serve`:

| Endpoint | What it does |
|---|---|
| `POST /api/evidence/{bundle_id}/verify` | The same verifier as `nova verify <bundle>.zip` (artifact digests, `manifest_hash`, every DSSE signature, signed subjects recomputed from the bundle) + RFC 3161 TSR + NovaSeal Merkle log inclusion. Returns `{valid, signature_ok, manifest_hash_ok, artifacts_ok, complete, no_extras, subjects_ok, attestations_verified, signer_trust, signer_fingerprints, members_signed, unsigned_members, seal_notes, timestamp_ok, timestamp_trust, log_integrity_ok, seal_available, errors[]}`. `signer_trust` is `anchored` only when every signer is in the operator's trust list (`NOVAFABRIC_EVIDENCE_TRUSTED_KEYS`, default `$NOVAFABRIC_HOME/evidence-trusted-keys.pem` — the server-side `--public-key`); without one it is `unanchored`: `valid` then proves consistency, not origin. |
| `POST /api/runs/{run_id}/validate` | Capsule schema + required-file check. Returns `{valid, errors[], run_id}`. |
| `GET /api/runs/{run_id}/redaction-proof` | Returns the full `redaction-proof.json` for a capsule (404 if not yet scanned). |
| `GET /api/assets/{name}/diff` | Field-by-field diff of two asset spec versions (`?from_version=&to_version=`). Returns `{added, removed, changed, identical}`. |
| `GET /api/holds` | List all active legal holds across all registries, from the hold store shared with `nova hold` (plus pre-unification locations). Returns `{total_active, registries[{name, holds[]}]}`. |
| `POST /api/holds` | Place a new hold in the shared store (`$NOVAFABRIC_HOME/registries/<registry>/holds.jsonl`), so `nova retention` and `nova capsule delete` honour it. Body: `{registry, reason, duration_days?}`. Path-traversal guard on registry name. Audited as `hold.create` with actor `serve-api:<fingerprint>`, the fingerprint of the credential that placed it (never the token). |
| `POST /api/holds/{hold_id}/release` | Release a hold by ID wherever it is stored (CLI- or API-placed). Needs the **`admin`** scope (ADR-0031); placing a hold needs `operate`. Returns `{released, hold_id, registry}`. 404 if unknown or already released. Audited as `hold.release` with actor `serve-api:<fingerprint>` of the releasing credential. |
| `POST /api/runs/{run_id}/replay/semantic` | Semantic similarity analysis: computes pairwise difflib similarity across model call responses. Returns `{similarity_score, matched_run_id, …}`. Read-only. |
| `POST /api/runs/{run_id}/replay/exact` | Exact replay eligibility check: validates `env.lock.lock_mode=deterministic` and `seed` on all model calls. Returns `{exact_eligible, exact_reasons[], exact_hash_count, …}`. Read-only. |
| `POST /api/runs/{run_id}/verify` | Full NovaSeal check on a capsule: DSSE signature + RFC 3161 timestamp + Merkle log inclusion (mirrors `nova verify`). Returns `{sealed, configured, signature_ok, timestamp_ok, log_integrity_ok, valid, errors[]}`. Returns `sealed=false` if capsule was not sealed. `configured=false` means no `novaseal.yaml` on this host: the capsule is then verified from its own files (no local log, no operator anchors), exactly as `nova verify` does, and every check is returned. An unusable `novaseal.yaml` returns `valid=false`. |
| `GET /api/lineage/{run_id}/emit-openlineage` | Emit OpenLineage events for a capsule run to the configured transport (mirrors `nova lineage emit-openlineage`). Returns `{ok, run_id, event_count, events[]}`. |
| `POST /api/assets/register-from-yaml` | Register an asset directly from a YAML spec string (mirrors `nova register`). Body: `{spec_yaml: "<yaml string>"}`. Returns `{ok, name?, error?}`. |
| `GET /api/reports/run-history` | Run history report; query params: `from`, `to` (ISO dates), `status` (`all\|ok\|error\|failed`), `agent` (name filter), `format` (`json\|csv`). Returns `{rows[], columns[], generated_at, report_type}`. |
| `GET /api/reports/eval-regression` | Eval regression report; params: `from`, `to`, `suite`. |
| `GET /api/reports/capsule-compare` | Side-by-side capsule diff report; params: `run_a`, `run_b`. `404` for a run that is not found; `changed` is empty when a manifest cannot be read. |
| `GET /api/reports/cost-burn` | Runs, model calls and tool calls per agent (no money amounts); params: `from`, `to`, `format` (`json\|csv`). |
| `GET /api/reports/throughput` | Agent throughput; params: `from`, `to`, `resolution` (`1h\|1d\|1w`; `1w` groups by calendar month). |
| `GET /api/reports/evidence-inventory` | Evidence bundle inventory; params: `from`, `to`. `verified` is the verdict `GET /api/evidence` gives (your `NOVAFABRIC_EVIDENCE_TRUSTED_KEYS` signer list and the TSA chain check applied); `signer_trust` says whether a trusted key was checked (`unanchored` = signed, but by any key). |
| `GET /api/reports/policy-audit` | Policy decision audit log; params: `from`, `to`, `policy_id`, `result` (`pass\|fail\|warn`). This report, `eval-regression`, `seal-verification` and `release-comparison` answer `503` when the registry database cannot be read (corrupt or locked), never an empty result. |
| `GET /api/reports/seal-verification` | NovaSeal verification status for all capsules; params: `from`, `to`. |
| `GET /api/reports/executive-summary` | Management summary across key metrics; params: `from`, `to`. |
| `GET /api/reports/release-comparison` | Latest eval scores of two NovaFabric versions; params: `version_a`, `version_b`. A row with `evaluated: false` has no score on one side (`reason` says which), so its `regression: false` is not a pass. `404` for a version with no recorded eval result; results recorded by earlier releases carry no version. |
| `GET /api/kg/entity-queue` | List all pending `ReviewItem` records from the Tier-3 human review queue. Returns `{ok, count, items[]}`. |
| `GET /api/kg/entity-queue/stats` | Return pending/approved/rejected counts for the review queue. Returns `{ok, pending, approved, rejected}`. |
| `POST /api/kg/entity-queue/{item_id}/approve` | Approve a review item. Body: `{canonical}`; `resolved_by` is recorded as `serve:<token fingerprint>`, not taken from the body. Returns `{ok, item_id, canonical}`. |
| `POST /api/kg/entity-queue/{item_id}/reject` | Reject a review item. No body; `resolved_by` is recorded as `serve:<token fingerprint>`. Returns `{ok, item_id, status}`. |
| `GET /api/compliance/audit/map` | Return compliance coverage matrix for all audit profiles (`nist-ai-rmf`, `eu-ai-act-high-risk`, `gdpr`, `soc2-type2`, `iso42001`, `scientific-reproducibility`). Mirrors `nova audit map --profile`. |
| `GET /api/compliance/erasure/status` | List persisted GDPR erasure requests from `$NOVAFABRIC_HOME/erasure.db` (ADR-0210, **experimental**). Params: `?subject_id=` (exact filter), `?limit=`. Returns `{cap003_enabled, requests[{request_id, subject_sha256, state, reason, requested_at, executed_at, capsule_ids[], receipt, receipt_sha256, error_class}]}`, newest first. |
| `GET /api/runs/{run_id}/children` | Return parent capsule metadata and list of child capsule summaries for a distributed/parent-child run. Returns `{ok, run_id, parent_status, child_count, children[{run_id, status, edge_type, exit_code}]}`. |

**v0.34.0 additions** — regulatory compliance export endpoints:

| Endpoint | What it does |
|---|---|
| `GET /api/compliance/euaiact/status` | EU AI Act Art.12 configuration — `high_risk`, `provider_mode`, `retention_months` (retention applied), `log_retention_floor_months` (6, Art. 19(1)/26(6)), `documentation_retention_months` (120 in provider mode, Art. 18(1), else `null`), `deadline` (the Art. 50 date, 2026-08-02; not the Art. 12 high-risk date). Mirrors `nova euaiact status`. Dashboard: **GovernanceTab → EU AI Act Art.12 Status**. |
| `POST /api/compliance/euaiact/export` | Art.12 structured log export. Body: `{from_date?, to_date?}` (ISO 8601). Both bounds are inclusive; a bare date covers its whole UTC day, a UTC offset is converted, and a time without one is read as UTC. Returns `{ok, records[], count, retention_months, log_retention_floor_months, documentation_retention_months, mode}`. Mirrors `nova euaiact export`. Dashboard: **GovernanceTab → EU AI Act Export**. |
| `POST /api/compliance/export/rocrate` | RO-Crate v1.1 ZIP export for a run ID. Body: `{run_id}`. Returns `{ok, filename, zip_base64, size_bytes, note}`. Mirrors `nova export-rocrate`. Dashboard: **ComplianceTab → RO-Crate Export** (one-click browser download). |
| `POST /api/lineage/export-prov` | W3C PROV-JSON lineage document for a run ID. Body: `{run_id}`. Returns `{ok, run_id, document, note}`. Mirrors `nova lineage export-prov`. Dashboard: **LineageTab → PROV-JSON Export**. |
| `POST /api/compliance/export/c2pa` | C2PA v2.3 manifest for a run ID. Body: `{run_id, include_training_mining?}`. Returns `{ok, run_id, manifest, note}`. Mirrors `nova export-c2pa`. Dashboard: **ComplianceTab → C2PA Export**. |
| `POST /api/compliance/export/ropa` | GDPR Art.30 RoPA entry for a run ID. Body: `{run_id, controller_name?, controller_contact?}`. Returns `{ok, run_id, document, completeness, missing_fields, note}`. Mirrors `nova export-ropa`. A capsule whose `.seal` fails verification is refused: HTTP 409, `detail` = a message that names the run id and `nova verify`, never a server path, no document (the CLI exits `2`); an unsealed capsule still exports, unsigned. Dashboard: **ComplianceTab → GDPR Art.30 RoPA Export**. |
| `POST /api/compliance/export/aibom` | CycloneDX 1.7 AI-SBOM for a run ID. Body: `{run_id}`. Returns `{ok, run_id, bom_format, serial_number, component_count, components, generated_at, note}`. Mirrors `nova export-aibom`. Dashboard: **ComplianceTab → AI-SBOM Export**. |
| `POST /api/compliance/export/nist-rmf` | NIST AI RMF 1.0 quantitative risk report for a run ID. Body: `{run_id}`. Returns `{ok, run_id, overall_score, risk_level, metrics, missing_evidence, generated_at, note}`. Mirrors `nova export-nist-rmf`. Dashboard: **ComplianceTab → NIST AI RMF Report**. |
| `GET /api/aibom/status` | CRA SBOM compliance coverage across all capsules. Returns `{ok, regulation, cra_deadline, spec_version, capsule_directory, total_capsules, capsules_with_aibom, capsules_missing_aibom, capsules_invalid_aibom, coverage_status}`. Mirrors `nova aibom status`, A capsule is covered only when its `aibom.json` passes the `nova aibom validate` check. `capsules_invalid_aibom` counts the files that do not (empty, corrupt, schema-invalid or linked); `capsules_missing_aibom` counts capsules with no file. Dashboard: **ComplianceTab → AI-SBOM Coverage Status**. |

**v0.12.8 fixes** — eval results panel:

- **Null score → `—`** — when an eval suite stores `{"score": null}` (binary pass/fail, no numeric score), the panel now shows a muted `—` instead of `0.00`. Prevents false-zero interpretation.
- **Empty suite name → `(unknown suite)`** — if `suite_name` is blank in the database, the row label falls back to italic `(unknown suite)`.

**v0.12.7 additions** — dashboard UI coverage Phase 1:

- **Infra tab** — 10 Phase 0–6 cluster-scale component status cards (NovaSeal, Collector, Object Store, Metadata DB, Lineage at Scale, Parent/Child, Server Mode, Eval Suites, Policy Gates, Run Capsule) with `shipped / partial / placeholder / planned` badges.
- **Commands tab (35 builders)** — expanded from 13 to 35 command builders across 4 journey tracks (Debug & Replay, Govern & Approve, Audit & Lineage, Infrastructure & Scaling). Live preview + copy for every builder.
- **Lineage QueryPanel** — interactive provenance / blast-radius / replay-chain query panel in the Lineage tab. Live CLI equivalent preview.
- **Context-aware autocomplete** — every database-reference input (Lineage ref, Diff run A/B, Holds registry, Policy resource ref) shows live-filtered suggestions from loaded data. Extended in v0.30.3 to full 100% coverage: `deploymentId` / `incidentId` (localStorage MRU via `useLocalMru`); `subjectId` panels; `runId` in AssurancePanel and StorageOpsCard (live-fetched).
- **`Makefile` `bundle` target** — `make bundle` rebuilds the web dashboard and rsyncs to `src/novafabric/serve/static/`. `make serve-local` rebuilds and starts the server.
- **`Makefile` `serve-topology-only` target** — `make serve-topology-only` starts `nova serve --experimental --topology` without rebuilding the SPA; useful on remote servers without npm/Node installed. Use `make serve-topology` on dev machines that need to rebuild the SPA first.

```bash
pip install 'novafabric[serve]'   # one-time, opt-in (FastAPI + uvicorn)
nova serve --experimental
nova serve --experimental --port 8080 --no-browser
nova serve --new-link --port 8080                  # another link for that server
nova serve --new-link --scope read                 # a link that can only look
nova serve --end-sessions                          # sign every browser out, no restart
nova serve --experimental --capsule-dir ~/runs/2026-04
```

Mandatory flag: `--experimental`. Without it the command prints the gate banner and exits cleanly.

| Flag | Default | Purpose |
| --- | --- | --- |
| `--experimental` | (required) | Acknowledges the experimental gate. |
| `--port` | `4321` | TCP port. |
| `--host` | `127.0.0.1` | Bind address. Refuses non-localhost without `--insecure`. |
| `--capsule-dir` | `$NOVAFABRIC_CAPSULE_DIR`, else `$NOVAFABRIC_HOME/capsules/` | Where to look for capsules (the store `nova capture` writes to). A capsule whose `capsule.yaml` is not valid UTF-8 YAML holding a mapping is left out of the run list rather than failing it. |
| `--db-path` | `$NOVAFABRIC_DB_PATH`, else `$NOVAFABRIC_HOME/registry.db` | Registry/lineage SQLite path; the startup panel prints the resolved path. |
| `--no-browser` | off | Don't auto-open a browser tab. |
| `--max-diff-calls N` | none on a local server, `100000` on a shared one (env `NOVA_SERVE_MAX_DIFF_CALLS`) | Largest comparison `GET /api/diff` answers, in model-call and tool-call records of both runs together; a larger one is a 413. `GET /api/runs/{id}` and the routes that load a whole run (diagnose, replay, some exports) hold one run to it, and to the three limits below ([API reference](api-reference.md#long-runs-paging-and-the-comparison-limits)). `nova diff` is not held to it. |
| `--max-diff-bytes N` | none on a local server, `60000000` on a shared one (env `NOVA_SERVE_MAX_DIFF_BYTES`) | The same, in bytes of both runs' `model-calls.jsonl` and `tool-calls.jsonl` (for `GET /api/runs/{id}`, of all the run's record files); either limit refuses. A paged run read (`limit` or `offset`) is refused with 413 when the record files exceed ten times this; it is never answered short. [What makes a server shared](api-reference.md#long-runs-paging-and-the-comparison-limits). To compare long runs on a shared server, raise the byte limit and size its memory for it. |
| `--max-diff-concurrency N` | none on a local server, `2` on a shared one (env `NOVA_SERVE_MAX_DIFF_CONCURRENCY`) | Most `GET /api/diff` requests answered at once; a further one is a 503 with `Retry-After` ([API reference](api-reference.md#long-runs-paging-and-the-comparison-limits)). `nova diff` is not held to it. |
| `--max-diff-values N` | none on a local server, `2400000` on a shared one (env `NOVA_SERVE_MAX_DIFF_VALUES`) | Most values `GET /api/diff` parses for one comparison, counted before parsing ([how](api-reference.md#long-runs-paging-and-the-comparison-limits)); more is a 413. |
| `--max-diff-depth N` | none on a local server, `100` on a shared one (env `NOVA_SERVE_MAX_DIFF_DEPTH`) | Deepest nesting `GET /api/diff` parses; deeper is a 413. |
| `--max-diff-manifest-bytes N` | none on a local server, `4000000` on a shared one (env `NOVA_SERVE_MAX_DIFF_MANIFEST_BYTES`) | Largest `capsule.yaml` or `env.lock` that `GET /api/diff` and `GET /api/runs/{id}` read; larger is a 413. |
| `--new-link` | off | Print a new single-use dashboard link for the server already running on `--port` (with `--topology`, a topology link too), then exit; nothing is started. A link works once, within 10 minutes. Run it with the server's `NOVAFABRIC_HOME`, as the same user; it exits `1` when nothing listens on the port or no server has used that home (**experimental**). |
| `--scope read\|operate` | unset: the link holds `admin` | With `--new-link` only (else exit `2`): issue a token of that scope and make the link stand for it; the token's fingerprint is printed, and revoking it ends the session ([API reference](api-reference.md#browser-sessions-the-dashboard-link-and-its-cookie), **experimental**). |
| `--end-sessions` | off | End every dashboard session and unused link of the server that uses this `NOVAFABRIC_HOME`, without restarting it, and revoke the `dashboard-link` tokens of scoped links, then exit. Other tokens stay valid. Exits `1` when no server has used that home; not with `--new-link` (exit `2`) (**experimental**). |
| `FORWARDED_ALLOW_IPS` (environment) | unset: no proxy is trusted | Addresses of the reverse proxies whose `X-Forwarded-Proto` / `X-Forwarded-For` `nova serve` believes. A TLS proxy on the same host needs `127.0.0.1`, or the session cookie is not marked `Secure` and redirects use `http`. |
| `--allowed-host NAME` | none (env `NOVAFABRIC_SERVE_ALLOWED_HOSTS`, comma-separated) | Also answer requests whose `Host` header is this name or IP address; repeatable ([Allowed hosts](#allowed-hosts), **experimental**). |
| `NOVAFABRIC_SERVE_DEV_CORS` (environment) | off | Allow a development dashboard on another loopback port to call this server ([development CORS](api-reference.md#cross-origin-dashboards-development-cors), **experimental**). |
| `--insecure` | off | Hidden flag: allow a non-loopback `--host`. Dangerous — put the server behind your own TLS terminator, or use `--tls-cert`/`--tls-key`. |
| `--tls-cert PATH` / `--tls-key PATH` | off | Serve HTTPS natively (ADR-0241, **experimental**); see [`nova serve --topology`](#nova-serve---topology) for the details. |

**Behind a reverse proxy.** If the proxy runs on the same host, does not add a forwarding header and no host is listed, set the [diff caps](api-reference.md#long-runs-paging-and-the-comparison-limits) explicitly (the `--max-diff-*` options or their `NOVA_SERVE_MAX_DIFF_*` variables), because the server then treats requests as local.

#### Allowed hosts

**Experimental.** `nova serve` answers requests whose `Host` header is `127.0.0.1`, `localhost` or
`[::1]`, and refuses the rest with 403 `host_not_localhost` (the DNS-rebinding defence). To reach
it under another name, typically through a reverse proxy that keeps the public `Host`, list it:

```bash
nova serve --experimental --allowed-host nova.example.org
NOVAFABRIC_SERVE_ALLOWED_HOSTS=nova.example.org,10.0.0.7 nova serve --experimental
```

- The match is exact, on the name without the port, ignoring case. There are no wildcards:
  `a.nova.example.org` and `nova.example.org.` (trailing dot) are other names.
- A value is one host name or IP address, without scheme, port or path. Write an IPv6 address with
  or without brackets, and a non-ASCII name in its `xn--` form. A bad value stops the start (exit 2).
- `--allowed-host`, when given, replaces the environment variable. Loopback names stay answered.
- It applies to every route, the static dashboard, the event streams and the WebSockets alike.
  `X-Forwarded-Host` and `Forwarded` are never read, and a request with two `Host` headers is refused.
- Listing a host makes the server a shared one, so the
  [comparison limits](api-reference.md#long-runs-paging-and-the-comparison-limits) are on by default.
  It changes no other check: the token is still required, no cross-origin access is added, and a
  non-loopback `--host` still needs `--insecure`.
- Open `/dashboard/` on the public name and keep the server URL the connect screen suggests, which
  is that address: another one is cross-origin and is refused. Then paste the token.

**Authentication.** The server binds `127.0.0.1`, validates the `Host` header, and requires a
session token on every `/api/*` request (the probes `GET /api/health`, `/livez`, and
`/readyz` are open). The browser is launched with a single-use link ticket in the URL, never the token;
scripts send it as a header — since **v0.97.0** an `Authorization: Bearer` header is accepted everywhere
`?token=` was, and it is now the only form accepted: `?token=` is refused on every route (plain HTTP
since **v0.111.0**; the live streams take a ticket from `POST /api/stream-ticket`):

```bash
curl -H "Authorization: Bearer $(cat ~/.novafabric/.serve-token)" \
  http://127.0.0.1:4321/api/stats            # preferred — keeps the secret out of shell
                                             # history, proxy logs, and Referer headers
curl "http://127.0.0.1:4321/api/stats?token=<token>"   # 401 since v0.111.0: use the header
```

Pin a stable token with `NOVAFABRIC_SERVE_TOKEN` for Docker/CI; otherwise it persists in
`$NOVAFABRIC_HOME/.serve-token` across restarts.

The dashboard and topology links carry a single-use `?ticket=` (valid 10 minutes), never the
token, and only when stdout is a terminal. Under systemd, `nohup`, Docker without `-t`, or CI,
stdout is a collected log, so the panel prints bare links, the token's fingerprint (a truncated
SHA-256, not the secret) and the token file; read the token from that file and paste it into
the dashboard's connect form.

The CLI is the canonical interface. Every dashboard action surfaces the equivalent `nova` command and writes to `~/.novafabric/dashboard-audit.jsonl`.

---

### nova serve --topology

Start the experimental live topology dashboard alongside `nova serve`. Requires `novafabric[serve]`. Adds three topology endpoints to the running server and serves the `packages/nova-dashboard/` SPA from `/topology/`.

> **Note:** `--topology` implies `--tv5`. Passing `--topology` automatically activates the
> TV-5 3D topology REST + WebSocket endpoints without needing a separate `--tv5` flag.

```bash
nova serve --experimental --topology
nova serve --experimental --topology --port 8080
# On a remote server where the SPA is already built (no npm/Node required):
make serve-topology-only
```

**Additional flag:**

| Flag | Default | Purpose |
|---|---|---|
| `--topology` | off | Enable topology endpoints + SPA. Automatically implies `--tv5`. Requires `--experimental`. |
| `--topology-louvain-resolution FLOAT` | `1.0` (env `NOVA_TOPOLOGY_LOUVAIN_RESOLUTION`) | Louvain clustering resolution for the topology view: lower merges into fewer, larger clusters; higher splits further. |
| `--tls-cert PATH` / `--tls-key PATH` | off | Serve HTTPS natively (ADR-0241, **experimental**). Both required together; the key must be `chmod 600` — unusable material refuses to start. Env: `NOVA_TLS_CERT_PATH` / `NOVA_TLS_KEY_PATH`. |

**Topology endpoints added when `--topology` is set:**

| Endpoint | Protocol | Description |
|---|---|---|
| `GET /topology/clusters` | HTTP + Apache Arrow IPC | Returns the full cluster layer (`ads.v1.cluster_layer`). Auth required. |
| `WS /topology/stream` | WebSocket — TDP v1 | Live graph delta stream. Requires `Sec-WebSocket-Protocol: nova-tdp-v1` header; rejects with code `4400` otherwise. Supports `subgraph_expand`, `subgraph_collapse`, and `resume_from` client messages. |
| `GET /metrics/stream` | SSE | Opened with a [stream ticket](api-reference.md#live-streams-tickets-and-token-re-checks) or a header. Real-time metric frames (`ads.v1.metric_frame`). Supports `Last-Event-ID` for reconnect gap recovery. |

**Dependencies** (added automatically via `novafabric[serve]` if `--topology` is used): `duckdb`, `pyarrow`, `networkx`, `python-louvain`.

---

### nova serve --tv5

Enable the experimental TV-5 3D Topology View. Mounts `/api/tv5/` REST + WebSocket endpoints and adds a **3D View (TV-5)** tab in the nova-dashboard SPA.

```bash
nova serve --experimental --tv5
nova serve --experimental --topology --tv5
nova serve --experimental --tv5 --port 8080
```

**Additional flag:**

| Flag | Default | Purpose |
|---|---|---|
| `--tv5` | off | Enable TV-5 3D topology REST + WebSocket API. Requires `--experimental`. |

**TV-5 endpoints added when `--tv5` is set:**

| Endpoint | Protocol | Description |
|---|---|---|
| `GET /api/tv5/live` | HTTP JSON | Current topology state: `windowId`, `nodeCount`, `edgeCount`, `layoutAgeMs`. |
| `GET /api/tv5/windows` | HTTP JSON | List available snapshot windows. Accepts `from` and `to` Unix timestamp query params. |
| `GET /api/tv5/snapshot/{windowId}` | HTTP JSON or msgpack | Return topology snapshot (positions, node types, edge count). Window IDs validated to `^[a-z0-9_-]+$`; path traversal blocked. Returns msgpack if the optional `msgpack` package is installed, else JSON. |
| `WS /api/tv5/ws` | WebSocket | Pushes `{type: "snapshot", windowId}` on every new layout. Client sends `{type: "subscribe", topologyId}` to confirm. |

**Environment variables:**

| Variable | Default | Purpose |
|---|---|---|
| `TV5_SNAPSHOT_DIR` | `$NOVAFABRIC_HOME/tv5_snapshots` | Directory for fine and coarse snapshot tiers. Refused (exit 2) inside a sealed capsule. |
| `TV5_MAX_FINE_SNAPSHOTS` | `288` | Maximum number of fine-tier snapshots to retain. |
| `TV5_MAX_COARSE_SNAPSHOTS` | `168` | Maximum number of coarse-tier snapshots to retain. |

**Notes:**

- TV-5 is experimental (ADR-0068). Server-side layout uses `networkx.spring_layout` as an FA2 approximation (OQ-030: Python fa2 is blocked at 100K nodes).
- `msgpack` is an optional runtime dependency; the server falls back to JSON automatically.
- Authentication: the three HTTP routes are `read`-scope routes. They accept the session token or any active
  issued token whose scope satisfies `read` (`read`, `audit`, `operate`, `admin`), sent as
  `Authorization: Bearer …` (`?token=` is refused since v0.111.0). Up to v0.106.0 they accepted only the session token, so an issued read
  token got 401. The WebSocket `WS /api/tv5/ws` accepted only the session token up to v0.120.0 (ADR-0228 OQ-2); *experimental*, since v0.121.0: it also takes an issued token that holds `read` or more, and closes when that token is revoked or expires.
- TV-5 does NOT require `--topology`, but `--topology` automatically implies `--tv5`. Both flags may be passed together without conflict.

**Environment variable:** `NOVA_DASHBOARD_DUCKDB_PATH` (default `~/.novafabric/dashboard.duckdb`) — path to the DuckDB database holding the cluster-layer topology.

The SPA at `http://localhost:4321/topology/` auto-fetches the cluster layer on mount, opens the TDP WebSocket stream, and renders the agent graph using Sigma.js 3 + Graphology 0.26 with FA2 incremental layout in a Web Worker.

**For the full capability matrix and limitations vs CLI, see [`dashboard.md`](dashboard.md).**

---

## Collector binaries (Phase 2 — cluster scale)

The Go module in `collector/` holds four binaries for the cluster ingestion tier:
`novafabric-spool-forwarder`, `novafabric-collector`, `novafabric-verifier` and the
`novafabric-hpc-hub` stub. They are separate from the Python `nova` CLI and need
Go 1.27.0 or newer. Every flag, environment variable, exit code and maturity label is in
the [collector reference](collector-reference.md). Install one directly:

```bash
go install github.com/MSKazemi/novafabric/collector/cmd/novafabric-collector@latest
go install github.com/MSKazemi/novafabric/collector/cmd/novafabric-verifier@latest
go install github.com/MSKazemi/novafabric/collector/cmd/novafabric-spool-forwarder@latest
go install github.com/MSKazemi/novafabric/collector/cmd/novafabric-hpc-hub@latest
```

`@latest` resolves to the newest commit on `main`; the collector module has no
release tags of its own yet. Or build them from a checkout:

```bash
cd collector
go build -o bin/novafabric-collector ./cmd/novafabric-collector
go build -o bin/novafabric-verifier  ./cmd/novafabric-verifier
go build -o bin/novafabric-hpc-hub   ./cmd/novafabric-hpc-hub
go build -o bin/novafabric-spool-forwarder ./cmd/novafabric-spool-forwarder
```

These binaries complement the Python SDK: agents keep emitting events through
`nova capture`. What works today (**experimental**) is `nova capture --emit-spool` →
`novafabric-spool-forwarder` → NATS JetStream, with **unsigned** envelopes. Signing
forwarded events at a hub and exporting them to Kafka are not implemented.

---

### novafabric-collector

Start the OTel Collector with the `novaseal_batch_signer` processor pre-bundled.
Suitable for both K8s (Deployment) and bare-metal gateway deployments.

```bash
novafabric-collector --config collector.yaml
novafabric-collector --config /etc/novafabric/collector.yaml
```

**experimental, and it cannot run a pipeline today.** `collector/cmd/novafabric-collector`
registers **only** the `novaseal_batch_signer` processor, plus the `file:`, `env:` and `yaml:`
configuration providers and a stderr-only telemetry factory: no receivers or exporters. A
`--config` loads and is checked, then exits `1` because a pipeline needs a receiver and an
exporter; `--help`, `--version`, `components` and `validate` work. The OCB config
(`collector/ocb/builder-config.yaml`, **experimental**) builds a separate distribution,
`novafabric-collector-ocb`, with the `otlp` receiver, `batch`, the NovaSeal processor and the
`debug`/`otlp_grpc` exporters but no `kafka` exporter. CI builds and smoke-tests it; nothing
publishes it (details in the [collector reference](collector-reference.md#ocb-build-config)).
The reference pipeline below shows the intended shape, not something you can run.

**Reference pipeline** (see `deploy/k8s/configmap-collector.yaml`):
```yaml
receivers:
  otlp:
    protocols:
      grpc:
        endpoint: "0.0.0.0:4317"
      http:
        endpoint: "0.0.0.0:4318"
processors:
  batch:
    send_batch_size: 1000
    timeout: 5s
  novaseal_batch_signer:
    keystore_endpoint: "${NOVASEAL_KMS_ENDPOINT}"   # not yet usable — see below
    fail_open: false          # default: fail-closed — unsigned batches are refused
    cache_ttl: 5m
    key_rotation_interval: 1h
    local_wal: false          # true only in dev
exporters:
  kafka:
    brokers: ["${KAFKA_BOOTSTRAP_SERVERS}"]
    topic: "nova.evidence"
service:
  pipelines:
    logs:
      receivers: [otlp]
      processors: [batch, novaseal_batch_signer]
      exporters: [kafka]
```

**`novaseal_batch_signer` processor options:**

| Option | Default | Description |
|---|---|---|
| `keystore_endpoint` | — | NovaSeal KMS mTLS endpoint. **Not yet usable** (**planned**): the KMS keystore needs an mTLS client certificate the processor config has no fields for, so a set `keystore_endpoint` makes the collector refuse to start rather than ignore it |
| `fail_open` | `false` | `false` = fail-closed: with no signer the collector **refuses to start**, and a batch that fails to sign is dropped; `true` = forward without a signature (logged as `forwarding batches UNSIGNED`) |
| `cache_ttl` | `5m` | Accepted, no effect yet |
| `key_rotation_interval` | `1h` | Accepted, no effect yet |
| `local_wal` | `false` | **Dev only.** Use a local Ed25519 key from `~/.novafabric/dev-keys/`. Emits a WARN on every signing call. Refuses when `NOVAFABRIC_ENV=production`. |

Today the only working signer is `local_wal: true`. Releases up to v0.107.0 built **no** signer from
the config in any build: every batch was forwarded unsigned, also with `fail_open: false`.

The processor places each batch's signature and key ID in `Resource.attributes`:
- `nova.batch.signature` — base64-encoded Ed25519 signature (88 chars)
- `nova.batch.signing_key_id` — UUID of the signing key

Metrics: the processor records `nova_batch_sign_latency_seconds` (per-batch signing time) and
`nova_invalid_envelope_version_total` in the Go Prometheus default registry. No binary serves
that registry over HTTP today, and `nova_batch_sign_errors_total` and
`nova_collector_forwarded_events_total` are defined but not incremented by any binary.

**K8s deployment (planned):** `deploy/k8s/` holds a namespace, ConfigMap,
Deployment, DaemonSet (Fluent Bit node collector) and Service manifest set. They do not
run as written today, and the collector image is not published
([deploy/k8s/README.md](../deploy/k8s/README.md#status)). The gateway Deployment runs as
a non-root user (uid 65532) with every capability dropped, a read-only root filesystem
and no Kubernetes API token; an image you build for it must not need root.

---

### novafabric-verifier

Verify a NovaSeal Ed25519 batch signature offline. Returns exit 0 if the
signature is valid, exit 1 if invalid or an input cannot be read, exit 2 on a usage error.
Releases up to v0.107.0 panicked on every signed batch (a nil context reached `Verify`) and could
never print `OK`; they also refused a standard SPKI public-key PEM as the wrong size.

```bash
# Verify with a PEM public key from the KMS
novafabric-verifier --batch batch.pb --pubkey kms-public.pem --key-id <key-uuid>

# Verify with the local dev key (matches what local_wal=true used to sign)
novafabric-verifier --batch batch.pb --local-wal
```

**Flags:**

| Flag | Required | Description |
|---|---|---|
| `--batch PATH` | yes | Path to a serialized OTLP `ResourceLogs` proto file |
| `--pubkey PATH` | one of | PEM Ed25519 public key: the standard SPKI `PUBLIC KEY` encoding a KMS exports, or a raw 32-byte body |
| `--key-id UUID` | with `--pubkey` | Key ID to verify against |
| `--local-wal` | one of | Use the dev key from `~/.novafabric/dev-keys/`. If that directory holds no key, a new one is generated and the batch reports `INVALID` |

**Output:**

```
# Success
OK key_id=a1b2c3d4-...

# Failure
INVALID key_id=a1b2c3d4-... error=signature mismatch
```

The verifier re-runs the same canonical-encoding pre-pass that the signer used
(ADR-001: strip `nova.batch.signature` + `nova.batch.signing_key_id`, sort
`Resource.attributes` by key, sort each `LogRecord.attributes` by key, marshal
with `proto.MarshalOptions{Deterministic: true}`). If the bytes differ between
signer and verifier, the signature will fail.

---

### novafabric-hpc-hub

**future design — not implemented** (no target version on the roadmap). The binary exists so the build target and the Prolog hook are in
place, but it does nothing yet: it parses the flags below and **exits `1`** with
`novafabric-hpc-hub is not implemented`. It does not subscribe to NATS, sign, or publish to Kafka,
and it does not read or create a signing key or contact a KMS. (Up to v0.107.0 it took a key,
logged "starting" and waited for a signal while processing nothing.)

The intended design — **future design**, no implementation — is a cluster-boundary hub that
subscribes to `nova.<cluster_id>.aggregate`, signs each batch with NovaSeal and publishes the signed
batches to a Kafka regional topic, so compute nodes (leaf NATS instances) never touch the NovaSeal
keystore and only the hub node needs KMS network access.

**Flags** (accepted today so an existing invocation gets the message above, not a flag error):

| Flag | Env override | Default | Description |
|---|---|---|---|
| `--cluster-id` | `NOVAFABRIC_CLUSTER_ID` | — | **Required** (exit `2` without it). Cluster identifier |
| `--hub` | `NOVAFABRIC_HUB_ADDRESS` | — | NATS hub address (`nats://...`) — unused |
| `--kms` | `NOVASEAL_KMS_ENDPOINT` | — | NovaSeal KMS endpoint — unused |
| `--local-wal` | `NOVAFABRIC_KMS_LOCAL_WAL=1` | false | Dev key — unused |
| `--job-id` | `SLURM_JOB_ID` | — | Slurm job ID |
| `--spool` | — | — | Spool directory for this job |

For signing batches today, use the collector's `novaseal_batch_signer` processor
(`local_wal: true`; see [novafabric-collector](#novafabric-collector)).

---

### HPC Slurm integration

For Slurm cluster deployments, the collector provides Prolog/Epilog scripts that
set up a per-job spool and, at job exit, drain it (experimental), ask JetStream about the per-job
stream and stop the leaf process.

**Installation** (run on all Slurm compute nodes):
```bash
# 1. Copy scripts to compute nodes
cp deploy/hpc/prolog.sh /etc/novafabric/prolog.sh
cp deploy/hpc/epilog.sh /etc/novafabric/epilog.sh
chmod 755 /etc/novafabric/prolog.sh /etc/novafabric/epilog.sh

# 2. Add to slurm.conf (requires Slurm admin)
Prolog=/etc/novafabric/prolog.sh
Epilog=/etc/novafabric/epilog.sh
PrologFlags=Alloc
```

**Per-job lifecycle:**
1. **Prolog** — creates `/tmp/novafabric/$SLURM_JOB_ID/` and, if a `novafabric-hpc-hub` binary is on `PATH`, starts it. **future design:** that binary is a stub that exits `1` as not implemented, so no leaf NATS instance is started by it today. The spool, and each file the prolog writes in it, is used only when it is owned by the user the prolog runs as and is not a symbolic link. Exits 0.
2. **Job runs** — agents write events to the spool via SDK hooks. **future design:** a per-job leaf node that buffers them and forwards to the cluster hub; no leaf runs today (step 1).
3. **Epilog** — first drains the spool with `novafabric-spool-forwarder --drain-until-empty` (experimental; skipped and logged when the binary is not installed; the spool is never deleted, and what was not forwarded stays in it). It then sends one JetStream request for `novafabric-$SLURM_JOB_ID` (`nats request --raw '$JS.API.STREAM.INFO.…'`, capped at `${NOVAFABRIC_EPILOG_FLUSH_TIMEOUT:-50}` s of wall clock) and writes the answer to `epilog.log`, then stops the leaf process (SIGTERM, SIGKILL after 5 s) if the PID in `hpc-hub.pid` still belongs to `novafabric-hpc-hub`. It uses the job's spool directory only when that is a real directory owned by the user the epilog runs as. No NovaFabric component creates that stream yet, so the usual answer is `stream not found`. **Always exits 0** to prevent Slurm from draining the node.

**Lustre/NFS safety:** The spool uses `rename(2)` as its only atomic commit primitive. No `flock`, `mmap`, or `fcntl` calls are used — these are unsafe on shared network filesystems. On nodes without local NVMe, set `NOVAFABRIC_HPC_STORAGE=lustre` and `LUSTRE_SPOOL_PATH` to put the per-job spool on Lustre (`$LUSTRE_SPOOL_PATH/$SLURM_CLUSTER_NAME/$SLURMD_NODENAME/$SLURM_JOB_ID`). Using the spool as the NATS leaf store is **future design** (no leaf runs today).

**Reference:** `deploy/hpc/README.md`, `deploy/hpc/ansible/`, ADR-0028, ADR-0043.

---

## Governance commands (v0.16)

### nova classify run

Classify an AI system's risk tier against EU AI Act Annex III, NIST AI RMF, and OMB M-24-10,
from a YAML description or from flags.

```bash
nova classify run --input system.yaml
nova classify run --input system.yaml --json
nova classify run --name "Loan scorer" --domain finance --context credit_scoring --affects-rights
```

**Options:**
- `--input PATH` / `-i` — YAML file describing the AI system (`AISystemRecord` fields below). `--name`, `--domain`, `--context` and `--description` given alongside it override the file's values.
- `--name TEXT`, `--domain TEXT`, `--context TEXT` — required together when `--input` is not given; `--description TEXT` is optional
- `--biometrics` / `--affects-rights` / `--general-purpose` — risk-relevant properties, each with a `--no-…` form (default: off)
- `--role [provider|deployer]` — operator role (default: `deployer`)
- `--subject-count N` — estimated number of persons affected
- `--json` — emit the raw JSON result

The vocabulary versions in force are listed by `nova classify list-vocabularies`.

**Keyword matching.** Vocabulary keywords match **whole words**, case-insensitively (`exam` does not
match "example", `credit` does not match "accredited"), and a keyword-only prohibited practice needs
co-occurring signals: *subliminal manipulation* fires on `subliminal` or `below threshold of
consciousness` alone, or on two of `manipulate`/`manipulative`/`dark pattern`; *vulnerability exploitation*
needs two of `vulnerable`/`exploit…`/`disability`/`elderly`/`children` together with
`affects_fundamental_rights`. A vocabulary can set `strong_keywords` and `min_keyword_matches` the same way.
The result is a rules-based screening aid, not a legal determination. Releases up to v0.107.0 matched raw
substrings and tiered a parcel-handling robot arm "prohibited".

**Exit codes:** `0` = classified; `1` = prohibited tier detected; `2` = bad input (file not found, YAML not a mapping, unknown or invalid field, missing required flags).

**AISystemRecord fields:** `name`, `description`, `use_case_domain`, `deployment_context`, `uses_biometrics` (bool), `affects_fundamental_rights` (bool), `is_general_purpose` (bool), `operator_role` (`provider` | `deployer`), `subject_count_estimate` (int, optional). An `--input` file with any other key is refused (exit 2), so a misspelled field is never dropped. The domain is compared case-insensitively, with spaces and hyphens read as `_` (`Law Enforcement` is `law_enforcement`).

### nova classify list-vocabularies

List all available classification vocabularies.

```bash
nova classify list-vocabularies
```

### nova classify from-capsule

Classify the AI system declared in a capsule's `asset` block. Reads
`<capsule-id>/capsule.yaml` from the store `nova capture` writes (`$NOVAFABRIC_CAPSULE_DIR`,
else `$NOVAFABRIC_HOME/capsules`), or from `<data-dir>/capsules/` with `--data-dir`. A path
to a capsule directory works too. (Before 2026-10-23 the default was `~/novafabric-data`, a
directory capture never writes, so a default run exited 2 "Capsule directory not found".)

`asset.domain` and `asset.description` are required. Without them the command names the missing
field, exits 2 and classifies nothing. `asset.name`, `asset.deployment_context` (or
`asset.use_case`) and the other `AISystemRecord` fields listed above are used when present; an
absent property such as `uses_biometrics` is `false`. `nova capture` does not write an `asset`
block, and `schemas/run-capsule.schema.json` has no such field, so for a capture as written use
`nova classify run`.

```bash
nova classify from-capsule 01HXAY7M5JZ8R7K4P9DPBYK2WX
nova classify from-capsule 01HXAY7M5JZ8R7K4P9DPBYK2WX --data-dir /srv/nova-data --json
nova classify from-capsule ./path/to/capsule/
```

**Reference:** `src/novafabric/governance/`, `src/novafabric/cli/classify.py`, ADR-0056.

---

## Compliance audit commands (v0.16)

All five commands work over a set of capsules and take `--profile` / `-p` (default
`nist-ai-rmf`; a profile ID or the path to a custom profile YAML) — except
`nova audit verify`, which checks one report file. Without `--data-dir` they read the
capsules `nova capture` writes: `$NOVAFABRIC_CAPSULE_DIR`, else `$NOVAFABRIC_HOME/capsules`.
`--data-dir` / `-d ROOT` reads `ROOT/capsules/` instead. (Earlier versions defaulted to
`~/novafabric-data`, a directory capture never writes, so a default audit scanned no
capsules.)

**Available profiles:** `nist-ai-rmf`, `eu-ai-act-high-risk`, `gdpr`, `soc2-type2`, `iso42001`, `scientific-reproducibility`.

An unknown profile ID (and no such file) exits 1. A custom profile file that is not valid
YAML, or lacks a required field (`id`, `name`, `framework`, `version`; per control `id`,
`title`, `description`; per evidence requirement `evidence_type`, `description`), exits 2
with one line naming the file and the field — before the L25 fix it raised a bare
`KeyError` traceback, and `nova serve`'s audit endpoints answered 500 instead of 422.

### nova audit map

Map capsule evidence to a profile's regulatory controls and report coverage gaps. Exits 1
if any required control has no evidence (with or without `--json`; releases up to v0.107.0
always exited 0). The `seal_signature` evidence type means
a capsule's NovaSeal seal **verifies** — signature, content binding and capsule id, the signer
self-asserted; a file merely named `seal-bundle.json` no longer counts, and a genuine `.seal/`
now does. The types read from a `.jsonl` stream need at least one JSON object record in it: a
file of garbage or torn lines is not evidence.
The summary's `Seals` line counts capsules: `Seals : N of M capsules carry a seal that verifies
and covers their evidence`. It used to print `Seals: verified` when **any one** capsule's seal
verified, which read as "the capsules are sealed" though an unsealed capsule is not a finding.
Only a seal that also names the evidence streams counts (a `seal_unbound` one does not). `--json`
carries the number as `sealed_capsule_count` (additive; absent from older reports).
The `pii_scan` evidence type is the PII redaction manifest `redaction_manifest.json` that
`nova capture --pii-subject` writes (it must parse); every capture's `redaction-proof.json` is
the *secret* scanner's proof and no longer makes GDPR Art.17 / Art.5 / Art.25 "covered".

**Unsealed capsules, and when seals are required (works today).** A capsule with no `.seal` cannot
be told from one whose seal was removed. **Seals are required** when sealing is configured on the
host (`novaseal.yaml`, or `NOVAFABRIC_SEAL_CONFIG`; a configuration that does not load counts), or
when `--require-seal` is given. Then only files that a verifying seal covers are scored, so deleting
a `.seal` never raises a score; a requirement only an unsealed file would meet is listed in
`evidence_missing` with `integrity not established (no seal that verifies covers the file)`.
Otherwise the files of an unsealed capsule are scored as before. In both cases such a capsule gets a
non-blocking `integrity_not_established` finding (the summary prints one line with their number),
and each control lists in `evidence_integrity_not_established` the requirements no sealed file
meets and in `integrity_not_established_capsule_ids` the capsules whose files no verifying seal
covers. `seal_required` says which rule the report used. All four are additive. Where seals are not
required, deleting a `.seal` can still raise a score: use `--require-seal` to judge capsules that
should be sealed, for example on a machine that did not record them.

**A tampered seal is a finding, not just missing evidence.** A capsule whose `.seal` exists but fails verification (for example a
member or the manifest edited after sealing, a damaged or substituted seal, or a `.seal` that is
a link or not a directory) is reported as a `seal_invalid` finding naming the capsule: in the
summary (above the `Seals` count), in `--json` as `findings[]` (additive and
optional; `[]` when there is none), and in `nova audit report` (text and JSON-LD).
`nova audit map` and `nova audit coverage` also exit 1 on such a finding, even when every
control is covered or the threshold is met. None of
that capsule's files is scored, in either mode. A file a verifying seal does not cover (added
after sealing) is not counted as evidence (works today). Deleting the broken `.seal` removes the
finding, so keep a copy of a capsule under investigation. `evidence_seal_verified` keeps its meaning
(at least one capsule's seal verified). A valid seal means the bytes it names are unchanged
since sealing; it does not say who signed them.

**Why a seal failed (works today).** Every `seal_invalid` / `seal_unbound` finding (audit and
`nova evidence bind`), the exporters' refusal (`… failed seal verification (reason: …)`, CLI and
HTTP 409) and `POST /api/kg/ingest` (`seal_reason`) name a stable reason code, additive and
optional: `evidence_modified` (a file the seal binds was edited, removed or substituted),
`signature_invalid`, `certificate_not_bound` (a signature entry carries a certificate whose
public key is not the key the signature verified under), `seal_is_a_link`,
`seal_not_a_directory`, `seal_unreadable`, `capsule_id_mismatch`, `capture_tampered`, `special_entry`, `log_integrity_failed`,
`timestamp_invalid`, `signing_intent_mismatch`, `signer_chain_invalid` (the `ca_bundle` in
`novaseal.yaml` does not vouch for the signer), `timestamp_untrusted` (its `tsa_ca_certs` do not
vouch for the timestamp, or there is none), `verification_error` or `seal_failed` for a seal that
fails, and
`unbound_files` or `no_evidence_digests` for one that verifies but does not bind the evidence
streams. `nova verify <capsule>` still prints every failed check in full.

**A seal that verifies but does not bind the evidence streams is a notice (`seal_unbound`,
works today).** A seal made before ADR-0251 carries no `evidence_digests` (it signs the manifest
only), and a stream added to a capsule after sealing is not named by its seal; either way the
seal verifies but could not show an edit to those streams. Each such capsule gets a
`seal_unbound` finding (the streams are the ones knowledge-graph ingest reads, and each capsule
is verified once). The finding is **non-blocking**: by itself it never changes an exit code or
`gate_passed`; only `seal_invalid` blocks. What is counted does change the score: a file such a
seal cannot verify is not evidence (below), so `nova audit coverage` can fall under its
threshold. The summary prints it as a `Notice` instead of an
error line and does not count it in the `Seals` line, `--json` lists it in `findings[]`, and
`nova audit report --format text` prints `NOTICE seal_unbound`. It does not say the capsule was
edited: `nova verify <capsule>` shows what the seal covers. A capsule whose seal names every
evidence stream is not a finding. Making `seal_unbound` blocking would fail every capsule sealed
before ADR-0251, which is a separate owner decision. An added file, a stream or
`redaction_manifest.json`, is not counted toward coverage. A seal made before ADR-0251 names no
file, so its capsule's streams and `redaction_manifest.json` are unverifiable and are not counted
either; a required one that only such a capsule holds is listed as missing with "files not
individually covered by the seal (seal predates per-file digests)". The seal itself still counts
as seal evidence. A never-sealed capsule's files are counted unless seals are required.

`GET /api/compliance/audit/coverage` returns the same decision additively: `findings` (the
list above: `seal_invalid`, `seal_unbound` and `integrity_not_established`) and `gate_passed` (score at or above the
threshold **and** no blocking finding, the CLI's exit decision; a `seal_unbound` finding does
not change it). `threshold_met` keeps its meaning (score at or above the threshold only), so
read `gate_passed` to gate on it. `POST /api/compliance/audit/report` returns the whole report,
`findings` included; `GET /api/compliance/audit/map` lists checkers and scans nothing.

**Not captured by this version.** The `tool_permissions` and `policy_events` evidence types
read `tool-permission-events.jsonl`, which no NovaFabric producer writes today. When no scanned
capsule carries that file, those requirements are listed under `evidence_not_captured` instead
of `evidence_missing`: a control made only of them is reported `not_applicable` and excluded from
`overall_score` (counted in `not_captured_controls`); a control that also has captured evidence is
at most `partial`, never `covered`. Once any capsule carries the file, it is evaluated normally.

```bash
nova audit map --profile nist-ai-rmf
nova audit map --profile eu-ai-act-high-risk --capsule 01HXAY7M5JZ8R7K4P9DPBYK2WX
nova audit map --profile gdpr --json
```

**Options:** `--capsule ID` — audit that one capsule only: the counts, the score and every
control's status describe it alone, a control it has no evidence for is `missing` and exits 1,
and an ID that names no capsule directory (or is not a single path segment) exits 2. Releases up
to v0.108.0 scanned every capsule and then hid the controls the named capsule had no evidence
for, so they never failed the gate; `--require-seal` — score only files a verifying seal covers
(also on `nova audit report`, `bundle` and `coverage`); `--json` — machine-readable output instead
of a table.
`--profile PATH` loads your own catalog — see
[Map evidence to your own control framework](tutorials/map-evidence-to-your-control-framework.md).

### nova audit report

Generate a full compliance audit report (JSON-LD by default).

```bash
nova audit report --profile nist-ai-rmf
nova audit report --profile gdpr --output report.json
nova audit report --format text
```

**Options:**
- `--output PATH` / `-o` — write the report to a file (default: stdout)
- `--format [json-ld|text]` — output format (default: `json-ld`)

### nova audit verify

Check that an audit report is well-formed JSON-LD with the report's schema. **The report is not
signed**, so this proves nothing about its contents: the score, the coverage and the seal flag are
what the report claims, and the output says so (`Seals: … claimed by the report, not re-checked
here`). The seal line repeats the report's `sealed_capsule_count` (`N of M capsules with a seal
that verifies…`), or "at least one capsule…" for a report written before the count existed. To
recompute them, run `nova audit map` against the capsules. Releases up to v0.107.0
printed `Report … is valid` and `Seals: verified` from the file's own field.

```bash
nova audit report --profile nist-ai-rmf --output report.json
nova audit verify report.json
```

For a coverage threshold gate, use `nova audit coverage --threshold`.

### nova audit bundle

Export the audit report and every contributing capsule evidence file as a ZIP archive.

```bash
nova audit bundle --profile eu-ai-act-high-risk --output audit.zip
```

**Options:** `--output PATH` / `-o` — output ZIP (default: `audit-bundle.zip`).

The bundle also holds the files of capsules that are not scored because seals are required; the
report inside names them in `integrity_not_established_capsule_ids`.

A contributing capsule that holds a symbolic link refuses the bundle (exit 1, nothing
written); the bundle never follows a link.

### nova audit coverage

Show regulatory control coverage for the data directory and exit 1 if the score is below
the threshold — a CI gate for promotion.

```bash
nova audit coverage
nova audit coverage --profile eu-ai-act-high-risk --threshold 0.9
```

**Options:** `--threshold FLOAT` — minimum required coverage score, 0.0–1.0 (default: `0.8`).
`--require-seal` — score only files a verifying seal covers (always so where sealing is
configured).

Also exits 1, even at or above the threshold, when a scanned capsule carries a `.seal` that
fails verification (a `seal_invalid` finding, see [`nova audit map`](#nova-audit-map)). A capsule
with no `.seal` adds nothing to the coverage where seals are required. A `seal_unbound` finding (a valid seal that does not bind the
evidence streams) is printed as a notice and never changes the exit code.

**Reference:** `src/novafabric/compliance/audit/`, `src/novafabric/cli/audit.py`.

---

## Examiner exporter commands (v0.16)

### nova export-examiner bagit

Export a capsule as an RFC 8493 BagIt archive with SHA-256 checksums.

```bash
nova export-examiner bagit 01HXAY7M5JZ8R7K4P9DPBYK2WX \
  --data-dir ~/.novafabric/capsules/01HXAY7M5JZ8R7K4P9DPBYK2WX/ --output-dir ./exports
```

**Options:**
- `<capsule-id>` (required) — used as the bag name and External-Identifier
- `--data-dir DIR` / `-d` (required) — capsule directory containing `capsule.yaml` and the payload files
- `--output-dir DIR` / `-o` (required) — directory that receives `<capsule-id>-bag.zip`
- `--contact-email TEXT` — written to `bag-info.txt`
- `--no-audit-report` — leave `audit-report.json` out of the payload even if present

A capsule directory holding a symbolic link is refused (exit 1, no bag written).

So is a directory that is not the capsule named: one with no `capsule.yaml` or
`capsule-manifest.json` (such as the capsules root), or one whose `capsule.yaml` records another
`run_id` while the directory is not named `<capsule-id>` either.

**Seal check.** A capsule whose `.seal` fails verification (edited after sealing, or damaged,
substituted or not a directory) is refused: exit `2`, no bag and no output directory written, and the
message names `nova verify <capsule>`. A capsule with no `.seal` still bags, and a valid seal changes
nothing (it means the bytes it names are unchanged since sealing; it does not say who signed them). A
capsule holding a symbolic link, a symlinked `.seal` included, is refused first by the rule above (exit
`1`). The bag is not a forensic copy of a damaged capsule; copy such a capsule with an ordinary archive
tool. `POST /api/compliance/examiner/bagit` answers HTTP 409; its message names the run id, not the capsule's
path, which goes to the server log.

**Output:** BagIt ZIP containing `bagit.txt`, `bag-info.txt`, `manifest-sha256.txt`, `tagmanifest-sha256.txt`, and the capsule payload under `data/`. The payload is **every regular file of the capsule** — the streams, `inputs/`, `outputs/` and `.seal/` included — streamed and checksummed; a special file (FIFO, socket, device) is named in `bag-info.txt` as `Payload-Omitted`, and a capsule holding a symbolic link is refused. Releases up to v0.107.0 bagged only `capsule.yaml`, top-level ZIPs and `audit-report.json`, yet the checksums verified clean.

### nova export-examiner pccp

Export an FDA Predetermined Change Control Plan (PCCP) document — per FDA guidance for
AI/ML-based software as a medical device — comparing a baseline capsule with a proposed one.

```bash
nova export-examiner pccp --baseline 01HXBASE... --proposed 01HXPROP... \
  --data-dir ~/.novafabric/capsules/ --output pccp.json
```

**Options (all required):** `--baseline ID` / `-b` (the current, approved version),
`--proposed ID` / `-p` (the modification to evaluate), `--data-dir DIR` / `-d` (directory of
capsule sub-directories, or the capsule directory itself), `--output PATH` / `-o` (the PCCP JSON file).
A capsule directory given as `--data-dir` stands only for its own id (its directory name or its
manifest's `run_id`); any other id must be a sub-directory of it.

**What the document states.** If no `capsule.yaml` is found for either capsule, the command exits
`1` and writes no file. When a manifest records no `model_id` or `asset_name`, the modification
summary says so and does not state whether the model changed. No diff report is attached; compare
the two capsules with `nova diff`.

**Seal check.** `risk_controls` lists `NovaSeal signing` only when *both* capsules carry a valid
`.seal` (the bytes it names are unchanged since sealing; it does not say who signed them); with
no seal on either, or on one of them, it is empty. If either capsule has a `.seal` that fails
verification (edited after sealing, or damaged, substituted or not a directory), the command exits
`2`, writes no file, and names `nova verify <capsule>`; an unsealed capsule next to it does not hide that.

`POST /api/compliance/examiner/pccp` (dashboard) refuses the same capsule differently: HTTP 409, `detail`
= `examiner export failed:` plus a message naming the run id and `nova verify`, never a server path, and no
document. An unsealed capsule still exports, unsigned.

### nova export-examiner iso42001

Export an ISO/IEC 42001 AI Management System evidence package for an audit period.

```bash
nova export-examiner iso42001 --data-dir ~/.novafabric/capsules/ \
  --period 2026-01-01/2026-06-30 --output iso42001.zip
nova export-examiner iso42001 --data-dir ~/.novafabric/capsules/ \
  --period 2026-01-01/2026-06-30 --output iso42001.zip --control 6.1 --control 8.1
```

**Options:** `--data-dir DIR` / `-d`, `--period START/END` (ISO 8601 interval) and
`--output PATH` / `-o` are required; `--control` / `-c` selects ISO 42001 clauses (repeatable;
default: every supported clause). Dates are read as UTC, and a date-only `START` and `END` are both
inside the period: a capsule created at any time on the `END` date is included.

**Output:** ZIP containing `iso42001-evidence.json`, `control-narratives.json`, `capsule-index.json`, and `README.txt`.
Each clause is keyed by its ISO/IEC 42001 clause number; its `title` is a short NovaFabric summary of the
clause's topic, not the standard's heading. Keep the official wording in your licensed copy.

**Omitted capsules.** A capsule that cannot be placed in the period (no `created_at`, one that is not an
ISO 8601 time, a `capsule.yaml` that is not a mapping, or no `capsule.yaml`) is not listed as evidence.
`iso42001-evidence.json` then carries `omitted_capsules`, a `{capsule_id, reason}` entry for every one
(absent when there is none), and one warning on stderr gives the count and the first ids.
`POST /api/compliance/examiner/iso42001` returns the same list and says so in `note`.

**Seal check.** The package lists every capsule inside the audit period as evidence. If any of them has
a `.seal` that fails verification (edited after sealing, or damaged, substituted or not a directory), the
command exits `2`, writes nothing (not even the output directory) and names `nova verify <capsule>`; a
capsule with no `.seal`, or a valid one, still exports, and a broken seal on a capsule outside the period
does not block the package. `POST /api/compliance/examiner/iso42001` answers HTTP 409, naming the run id
and not the capsule's path. (`nova export-compliance iso42001 --capsule DIR` is a different command with the same rule.)

**Reference:** `src/novafabric/compliance/export/examiner.py`, `src/novafabric/cli/export_examiner.py`.

---

## HPC runner commands (v0.16)

The classes below only run the job. To get a Run Capsule, use
`nova capture --runner pbs` or `--runner lsf`, which drives the same classes.

### PBSRunner (Python API)

Run a capsule job on a PBS/Torque cluster:

```python
from pathlib import Path

from novafabric.runners import PBSRunner, RunnerJobSpec

job = RunnerJobSpec(
    run_id="01HXAY7M5JZ8R7K4P9DPBYK2WX",
    command=["python", "agent.py"],
    capsule_dir=Path("/shared/nova/01HXAY7M5JZ8R7K4P9DPBYK2WX"),  # shared filesystem
    env={},
    runner_options={"queue": "batch"},
)
result = PBSRunner().run(job)
print(result.exit_code, result.runner_status)
```

The runner submits via `qsub`, polls via `qstat`, and cancels via `qdel` on timeout or signal. Job script is injected at `PBS_JOBSCRIPT`. A job that `qstat -f` no longer lists is looked up with `qstat -x -f` (OpenPBS shows finished jobs only there; Torque's XML form is read too), and OpenPBS's `Exit_status` is read as the exit code. PBS's own values are mapped and reported as `killed`: a negative status (PBS could not run the job) gives exit 1, and `256+N` (killed by signal N) gives `128+N`. A job that left the queue with no exit status (for example deleted before it ran) is recorded as a failure. Logs are written to `stdout.<run_id>.log` / `stderr.<run_id>.log` in `output_dir`, so captures sharing an `output_dir` never read each other's output. Releases up to v0.107.0 polled a finished OpenPBS job until the timeout and used one `stdout.log` for every job.

### LSFRunner (Python API)

Run a capsule job on an IBM Spectrum LSF cluster:

```python
from pathlib import Path

from novafabric.runners import LSFRunner, RunnerJobSpec

job = RunnerJobSpec(
    run_id="01HXAY7M5JZ8R7K4P9DPBYK2WX",
    command=["python", "agent.py"],
    capsule_dir=Path("/shared/nova/01HXAY7M5JZ8R7K4P9DPBYK2WX"),  # shared filesystem
    env={},
    runner_options={"queue": "normal"},
)
result = LSFRunner().run(job)
print(result.exit_code, result.runner_status)
```

The runner submits via `bsub`, polls via `bjobs`, and cancels via `bkill`. The job script shell-quotes every exported value (the capsule path, `PYTHONPATH`, `extra_env`); `#BSUB` directive values cannot be quoted, so a `job_name`, `queue`, `walltime` or `output_dir` (which defaults to the capsule directory) containing whitespace or a line break is refused with `failed_setup` before anything is submitted, and `resource_requirement` is wrapped in double quotes. The PBS runner applies the same rules to its `#PBS` lines. Releases up to v0.107.0 interpolated these unquoted, so a capsule path with a space silently produced an empty capture. Only the job's own `stdout.<jobid>.log` / `stderr.<jobid>.log` is read; a missing one is empty (releases up to v0.107.0 fell back to another job's log in a shared `output_dir`). The job script is piped to `bsub` on stdin; it is never written to disk or put on a command line, because it carries the `extra_env` values.

---

## Evidence Fabric v1.0 commands (ADR-0066)

Requires `pip install novafabric[scale]` for full infrastructure support.

### nova schema list

List all canonical capsule event type names (cap-001, ADR-0066). The
vocabulary is 25 baseline types plus 8 extended span-taxonomy types
(ADR-0082, gap-011): `StateTransition`, `MemoryOperation`,
`GuardrailEvaluated`, `EvaluatorScored`, `RerankerApplied`,
`VectorRetrievalStarted`, `VectorRetrievalCompleted`,
`VectorRetrievalFailed` — 33 in total.

```bash
nova schema list
# RunStarted
# RunCompleted
# RunFailed
# ... (33 types total)
```

The extended span-taxonomy events have matching Pydantic models in
`novafabric.capture.events` (`StateTransitionEvent`, `MemoryOperationEvent`,
`GuardrailEvent`, `EvaluatorEvent`, `RerankerEvent`, `VectorRetrievalEvent`).
Identifiers, digests, scores, and counts are captured by default; raw content
payloads are opt-in (ADR-0021).

### nova cost report

Print a per-run LLM cost report for a tenant (cap-002, requires ClickHouse).

```bash
nova cost report --tenant acme --since-days 1
nova cost report --format json | jq .
```

Set `NOVA_CLICKHOUSE_URL` to enable ClickHouse integration.

**Where `cost_usd` comes from.** At ingest, a call's recorded `nova.cost` amount in
USD is stored as it is (a block with no `currency` is read as USD). A recorded
amount in another currency, or one that is negative or not finite, is stored as
unpriced: nothing is converted and no estimate takes its place. A call with no
recorded amount is priced as `nova cost estimate` prices it, from the merged
price catalog of the process that ingests it (cache reads included, cache writes
not priced); one with no token usage or no USD price is stored as unpriced. Rows
already in ClickHouse are not rewritten.

**Partial sums (works today).** `--format json` rows carry `unpriced_calls` and
`calls_without_tokens` (`null` if they could not be read), and every format prints a
warning on stderr when either is non-zero. An unpriced call adds `0.0` to `total_usd`,
so do not read `0.0` as free. The table and CSV columns are unchanged. Both counts come
from `nova.cost_events`; restart `nova serve` once so it adds `tokens_reported`. Rows
stored earlier read as reported.

**Token usage-type accounting (ADR-0132 — works today).** `nova capture`
automatically records the full provider-reported token usage breakdown on each
model-call record as an additive, optional `nova.usage` block — `cached_tokens`
(prompt-cache read), `cache_write_tokens`, `reasoning_tokens`,
`audio_input_tokens`/`audio_output_tokens`, `image_input_tokens`/`image_output_tokens`,
`total_tokens`, plus an open `extra` map for provider usage types NovaFabric does
not yet name. Values are copied verbatim from the provider payload (never
re-tokenized locally); an absent field means *not reported*, never zero. The
older `gen_ai.usage.input_tokens` and `gen_ai.usage.output_tokens` fields differ:
a captured call's record always holds them, so they read 0 when the provider sent
nothing, while `nova.usage` omits the count. The Ollama and Bedrock hooks write no
`nova.usage`, so on their records a 0 does not show whether a count was sent. At
capsule finalize the per-type sums are rolled up into an optional `usage_totals`
block in `capsule.yaml` — all offline, no server required. A `model-calls.jsonl`
line that is not valid JSON, or a count that is negative, not an integer or past the
int64 range, is skipped rather than summed. The ClickHouse-backed
`/api/cost/report` totals and per-model rows additionally include `cached_tokens`.
Per-usage-type *pricing* is provided by the local pricing catalog (ADR-0133 —
works today; see `nova pricing` and `nova cost estimate` below).

### nova cost estimate (experimental, ADR-0133)

Offline cost for one capsule's model calls — no ClickHouse, no server, no
network. The `calls` column counts logical calls: the wire hook's `transport` records
(one per HTTP attempt under an SDK call, ADR-0305) are not calls of their own. Each call's recorded `nova.cost` block is reported verbatim
(`basis=recorded`; it is never overwritten or recomputed). Calls without a
recorded cost are priced from the merged local pricing catalog and labeled
`basis=estimated`; models absent from every catalog layer stay `unpriced`
(cost 0.0, exactly the pre-catalog behavior). Row amounts and totals are summed
at full precision and rounded to 6 decimal places only when printed.
A `0`/`0` token pair with no `nova.usage` count means the provider sent no usage, so
the call is `unpriced`. So is a cut stream, or `input_tokens` with no output count:
its counts are only part of the call. `unpriced_calls` (JSON) counts the calls in no total; when it
is not zero the totals are lower bounds, and the table adds a `partial:` line.

```bash
nova cost estimate ~/.novafabric/capsules/<run_id>
nova cost estimate ./capsule --pricing-catalog ./pricing.yaml --format json
nova cost estimate ./capsule --at 2026-03-02      # price with the rate in force then
```

Each priced usage type is charged on its own count, and overlap is not
subtracted. Where a provider counts cached or reasoning tokens inside input or
output (OpenAI does), a catalog `cached` or `reasoning` price is added on top of
the input or output charge; it does not discount it. The built-in table prices
input and output, plus cache reads for Claude models, which Anthropic reports
outside `input_tokens`. Cache writes are never priced.

`nova serve` prices calls the same way when `/api/cost/report` answers from the
capsules (no ClickHouse): a recorded `nova.cost` wins, else the merged catalog of
the server process, with `./.novafabric/` read from its working directory. A call
with a non-USD price, no price or no token usage is counted in `unpriced_calls`.
Its rows name the response model, falling back to the request model.

The DuckDB accumulator, when it holds data, applies the same prices and the same
unpriced rule. It reads cache reads from an event's `nova.usage.cached_tokens` and
a recorded amount from its `nova.cost`; input and output counts come from
`tokens_in` / `tokens_out`. Events ingested by an earlier version have no cache
reads or recorded amount.

`GET /api/cost/pricing` lists the same merged catalog: one row per USD-priced
model, per 1k tokens, with `cached_price_per_1k_usd` (`null` if none) and the
`layer` the price comes from. Models priced in another currency are listed by
name in `non_usd_models`.

The report says where that happens. An estimated row lists, when not empty:

- `uncharged_usage_types`: reported tokens that no rate covered, so the amount
  leaves them out (`not charged:` in the table).
- `double_charged_usage_types`: tokens priced at their own rate and also inside
  the input or output charge (`charged twice:`).

Both are descriptions; no amount changes. Overlap is claimed only for calls whose
`gen_ai.system` is `openai` or `anthropic`.

**Distinct tokens.** `distinct_tokens` counts each token once, call by call:
input + output for OpenAI, and input + cache read + cache write + output for
Anthropic.

```json
"distinct_tokens": {"total": 335, "calls_counted": 2, "calls_unknown": 0, "unknown_reasons": {}}
```

`total` is `null`, never `0`, when there are no calls or any call cannot be
counted. The reasons are `unknown provider semantics`, `token counts not
captured`, `cache counters not captured` (Anthropic without `nova.usage`),
`contradictory token counts` and `unrecognised usage types`. It is a token count,
not a billable quantity. `nova cost usage-breakdown` and its API read the
provider-less `usage_totals` aggregate, so they cannot report it. Calls captured
through the OpenAI Responses API carry input and output counts only, so their
cached and reasoning tokens do not appear in the lists above.

The output carries the merged catalog's `sha256:` digest so the estimated
figures are reproducible against the exact pricing that produced them.
Estimated amounts are derived from user-asserted catalog prices — estimates,
never billing records (ADR-0066 wording stands).

### nova cost attribute (experimental, ADR-0146)

Read-only. Splits recorded spend into **productive** vs **wasted** outcomes with a
per-status breakdown. Reads a JSON document
`{runs: [{run_id, status, cost}], productive_statuses?}` (a run's `status` is
productive when it is in `productive_statuses`, default `["success"]`; everything
else is wasted). This is **descriptive evidence, never a verdict** — there is no
threshold, quota, or over-budget field; whether the wasted spend was acceptable is
the operator's call.

```bash
nova cost attribute runs.json
nova cost attribute runs.json --json
```

Exit codes: `0` rendered; `2` the input is missing or malformed. A run that is not
an object, or whose `cost` is negative, NaN or infinite, is malformed. This is the CLI
half of NF-148; a collector that derives per-run cost + status from the records a
capsule already holds is a documented follow-on.

### nova cost fairness (experimental, ADR-0146)

Read-only. Loads per-agent resource totals per dimension (`cost` / `energy` /
`calls`) from a JSON document `{totals: {dimension: {agent: total}}}` and prints a
fairness statistic per dimension — each agent's share, the Gini coefficient, and
the max/mean ratio. **Descriptive evidence, never a verdict**: no threshold, quota,
or pass/fail.

```bash
nova cost fairness totals.json
nova cost fairness totals.json --json
```

Exit codes: `0` rendered; `2` the input is missing or malformed. A total that is
negative, NaN, infinite or not a number, or a dimension that is not an
`{agent: total}` map, is malformed (`POST /api/cost/fairness` answers 422). This is the CLI
half of NF-150; a collector that derives the per-agent totals from a capsule is a
documented follow-on.

### nova cost rollup (experimental, ADR-0146)

Read-only, **report-only** (NF-142). Rolls the per-agent spend of an NF-141
`cost_attribution` facet **up** the acted-as delegation chain (ADR-0106 §NF-084)
so each granter carries its grantees' spend.

```bash
nova cost rollup delegation.json ./my-capsule           # reads facets.cost_attribution
nova cost rollup delegation.json 01KZ8Q... --json        # a run id works too
nova cost rollup delegation.json attribution.json        # or a JSON/YAML facet file
```

- `<delegation.json>` — grants in the `novafabric.trust.delegation` shape:
  `{grants: [...]}` (one ordered chain, root first) and/or
  `{chains: [{grants: [...]}, ...]}` (one chain per root-to-leaf path; their union is
  the tree). Only `granter_id` / `grantee_id` (and public keys, for linkage) are read.
- `<capsule|attribution.json>` — a capsule directory or run id, or a file holding the
  facet (bare, under `cost_attribution`, or under `facets.cost_attribution`). Every
  `currency` must be three uppercase ASCII letters (`USD`); a code such as `U$D` or
  `A1B` makes the facet malformed (exit `2`).

Per hop the report gives `self_cost` (`null` when nothing was attributed — absent is
not zero), `subtree_cost`, `grantees`, `granter`, and `depth`. The `conservation`
block reports `root_subtree_cost`, `run_total_cost`, `unchained_cost` (attributed
agents in no grant), `unattributed_cost`, and `ok` (root subtree == run total,
**exact `Decimal` equality**, no epsilon, and `unattributed_cost` not negative). Amounts
are decimal strings in the run total's currency. Agents attributed more than the run
total give a negative `unattributed_cost`, `ok: false` and an
`attribution_not_conserved` finding.

Structural problems are **findings**, not crashes, and set `basis: partial`:
`no_chain`, `broken_linkage` (the hop and the rest of that chain are dropped),
`self_delegation`, `cycle` (grants inside the cycle are ignored), `multiple_granters`
(rolled up under the smallest granter id only, so nothing is counted twice),
`unchained_agent`, `no_run_total`, `attribution_not_conserved`. Grant **signatures
are not re-verified** (`signatures_verified: false`) — the rollup reads identities
only. Nothing is written to the capsule: `cost_rollup` is not a registered facet.
Record-only — no threshold or budget verdict.

Exit codes: `0` report rendered (findings included); `2` an input is missing,
oversized (8 MiB / 10,000 grants / depth 256), or malformed (including a
cross-currency facet).

### nova cost usage-breakdown (experimental, ADR-0132)

Read-only. Reports the **composition** of a capsule's reported usage categories —
each one's share of their sum — plus the cached-read ratio and the factual
`has_reasoning_tokens` / `is_multimodal` flags. It accepts a capsule
`manifest.json` (reading its `usage_totals`) or a bare `usage_totals` object. It
reports **token composition only**: no cost/dollars (pricing is ADR-0133) and no
efficient/within-budget verdict. It honours the ADR-0132 "absent != zero" rule — a
usage type that was never reported is absent from the composition, never
zero-filled.

```bash
nova cost usage-breakdown my-capsule/manifest.json
nova cost usage-breakdown usage.json --json
```

**`counted_tokens` is not a token total.** It adds every reported category except
`total_tokens`, and categories can overlap. It is neither the number of distinct
tokens nor a billable quantity, and each `composition` value is a share of that
sum. The same applies to `POST /api/cost/usage-breakdown`.

- OpenAI counts `cached_tokens` inside the prompt and `reasoning_tokens` inside
  the completion. A call with 100 input (25 of them cached) and 50 output (20 of
  them reasoning) used 150 tokens; `counted_tokens` is 195.
- Anthropic reports cache reads and writes
  [outside `input_tokens`](https://platform.claude.com/docs/en/build-with-claude/prompt-caching),
  so those categories do not overlap.
- `usage_totals` records no provider and may combine several, so the command does
  not try to remove the overlap. A `total_tokens` in `usage_totals` adds only the
  provider-reported totals, so calls that reported none are missing from it.

`cached_read_ratio` is `cached_tokens / input_tokens`. It is the cached fraction
of the prompt for OpenAI-style counts. For Anthropic-style counts it is not, and
it can exceed 1.0.

Exit codes: `0` rendered; `2` the input is missing or malformed.

### nova pricing list|show|add (experimental, ADR-0133)

Local, user-extensible model-pricing catalog for offline cost accounting of
self-hosted, fine-tuned, and private models. A catalog is a single local
YAML/JSON file merged over the built-in price table; layers (lowest to
highest precedence): built-in `PRICE_TABLE` < user
(`~/.config/novafabric/pricing.yaml`, honors `$XDG_CONFIG_HOME`) < project
(`./.novafabric/pricing.yaml`) < `--pricing-catalog PATH`. A higher layer's
entries fully replace a lower layer's for the same `model_id`. Fully offline:
no remote registry, no price fetch — NovaFabric never ships live vendor
prices as truth; the built-in table is a convenience default you can
override.

An entry may carry any ISO-4217 `currency` (default `USD`); NovaFabric converts no
currency. The figures recorded during capture and summed by the cluster cost
store are USD (`cost_usd_estimated`, `cost_usd`), so a model priced in another
currency is recorded there as **unpriced** (`priced: false`), never its foreign
amount relabelled as dollars; a non-USD entry also replaces, not falls back to,
a built-in USD price for that model. `nova cost estimate` reports the entry's own
currency.

The built-in Claude prices follow the
[published list](https://platform.claude.com/docs/en/about-claude/pricing) as read
on 2026-12-10, including cache-read prices. Two limits make a Claude estimate low:
cache **writes** are not priced, and Claude Haiku 5.5 has no built-in price because
its price depends on the prompt length. Add your own catalog entry for it if one
flat price is good enough for you.

```bash
# Show the whole merged catalog and where each entry came from
nova pricing list
nova pricing list --json | jq .pricing_catalog_digest

# Resolve the effective price for one model (optionally as of a date)
nova pricing show mistral-7b-local
nova pricing show claude-opus-4 --at 2026-03-02

# Price a self-hosted model (writes ./.novafabric/pricing.yaml)
nova pricing add mistral-7b-local --input 0.10 --output 0.30 --unit per_1m \
  --source "internal GPU chargeback 2026-Q3"

# Effective-dated price history (idempotent per model_id + effective-from)
nova pricing add claude-opus-4 --input 0.012 --output 0.060 \
  --effective-from 2026-07-01 --source "negotiated enterprise rate H2 2026"
```

Prices are keyed by the ADR-0132 usage types (`--input`, `--output`,
`--cached`, `--reasoning`, `--audio`, `--image`) with per-`unit` math
(`per_1k`, `per_1m`; images are `per_image`), an ISO-4217 `--currency`
(default USD, never converted), and an optional `--effective-from` date —
the resolver picks the entry in force at the capsule's capture time.
`nova pricing add` writes the project catalog (`./.novafabric/pricing.yaml`) unless `--user`
(the user catalog) or `--catalog PATH` (an explicit file) is given. A catalog it cannot write
(a parent that is a file, no write permission) exits `1` with `Pricing error: cannot write catalog …`.
`nova capture` consults the merged catalog automatically when estimating
`cost_usd_estimated`, so self-hosted models get real figures instead of 0.0;
a malformed catalog is skipped with a warning and never fails a capture.
A catalog is malformed when it is not UTF-8, cannot be parsed, or fails validation (a price
`amount` must be a finite number ≥ 0); only that layer is skipped, the others still apply.
Catalog file schema: `schemas/pricing-catalog.schema.json`
(`schema_version 0.1.0`).

### nova storage inspect

Show where a run's dual-object split is stored, under the layout in effect.

```bash
nova storage inspect --run-id 01HXAY7MZPQRSTUVWXYZ
nova storage inspect --run-id 01HXAY7MZPQRSTUVWXYZ --json
```

The two layouts are not the same shape, and which one applies depends on whether the S3
backend is configured (`NOVA_S3_ENDPOINT_URL` or `NOVA_S3_BUCKET`):

| Layout | audit object | PII object |
|---|---|---|
| S3 | `audit/<run_id>/audit.json` | `pii/<run_id>/pii.json` |
| local | `<run_id>_audit.json` | `<run_id>_pii.json` |

The PII object is reported only when `NOVA_CAP003_ENABLED=true`.

This command **computes** names; it does not contact the store. An unknown run id yields
keys just as readily as a real one, so `existence_checked` is always `false` in the JSON
output. Use it to write a lifecycle or Object Lock policy, not to prove an object exists.

> **Corrected 2026-09-02.** This command, `GET /api/storage/inspect/{run_id}`, and the
> dashboard Storage Operations card all reported `<store>/<run_id>_audit.json` as the S3
> key, while the writer stored `audit/<run_id>/audit.json`. A lifecycle rule, Object Lock
> retention policy, or bucket policy scoped to the reported prefix would have matched **no
> object** — silently governing nothing. All three now read the writer's own helpers in
> `storage/dual_object_store.py`, and a cross-surface guard test pins the agreement.

### nova storage validate

Validate that an S3 backend supports Object Lock COMPLIANCE mode (cap-009).

```bash
nova storage validate --endpoint http://minio:9000 --bucket nova-capsules
# or via env vars:
NOVA_S3_ENDPOINT_URL=http://minio:9000 nova storage validate
```

Exits 0 only when the bucket's **default retention** mode
(`ObjectLockConfiguration.Rule.DefaultRetention.Mode`) is `COMPLIANCE`, and
prints `object_lock: COMPLIANCE` with the retention period. Exits 1 — naming the
mode it found — if Object Lock is absent or disabled, if the default retention is
`GOVERNANCE` (bypassable with `s3:BypassGovernanceRetention`), or if Object Lock
is enabled with no default retention rule (`object_lock: none`). A bucket that has
never had Object Lock configured is reported as `has no Object Lock configuration`
(the API's `error_class` is `ObjectLockNotSupportedError`), not as a connection error.

In 0.118.0 and earlier this check could not complete with boto3: it called an operation
that boto3 does not provide, so the command printed `Error connecting to S3` and exited 1
(the API's `error_class` was `AttributeError`) whatever the bucket's configuration.

### nova erasure request — NOT IMPLEMENTED

> **Corrected 2026-09-02.** This command was documented as queueing an erasure
> request. It did not. It printed `GDPR erasure request queued for run_id=…` and
> **exited 0 while doing nothing** — no queue row, no key destroyed — including
> for a run id that did not exist. On a GDPR Art.17 surface a false success is
> the most damaging behaviour available: the operator records an erasure as
> started and nothing started.
>
> It now fails loudly (exit `2`) and names the working path.

`--run-id` is still required, so an existing invocation reaches that message rather than a
usage error.

**Use instead:** [`nova pii erase <subject_id>`](#nova-pii-erase-subject_id) for
Art.17 DEK destruction (ADR-0069; experimental, covers PII captured with `--pii-subject`), or,
on `nova serve`, the dashboard's erasure flow (`POST /api/compliance/erasure/request`,
experimental, ADR-0210), which uses the persisted queue in `pii/erasure_queue.py` behind an
explicit confirmation and fails closed when crypto-shredding is unavailable;
`nova pii erasure-queue list` (experimental) lists that queue. A server-mode (`/v0`) erasure
route is **planned** (ADR-0210 D7), not implemented. *(Corrected 2026-12-11: this paragraph
named a `POST /v0/erasure` route and a "cap-003 gate"; neither exists.)*

### nova erasure status — NOT IMPLEMENTED

> **Corrected 2026-09-02.** This returned `status=pending` for **any** id,
> including ids that were never created — it consulted nothing. A status surface
> that cannot distinguish "pending" from "never existed" is worse than none on a
> compliance path. It now fails loudly (exit `2`). `--request-id` is still required, so an
> existing invocation reaches that message.

The erasure receipts written by `nova pii erase` are the record of what actually
happened; requests made through the dashboard's erasure flow are listed by
`nova pii erasure-queue list` (experimental).

### nova policy capture-level get

**Status: experimental** (cap-004, ADR-0066). Print the capture level this process resolves: the
`NOVA_CAPTURE_LEVEL` environment variable, or `standard` when it is unset or not a known level.

```bash
nova policy capture-level get
# Current capture level: standard
```

### nova policy capture-level set

**Status: experimental.** Validate a level and print the variable to export. It **persists nothing** —
there is no policy store, and the level comes only from the environment of the process that captures,
read once as each run starts. An unknown level exits `1`.

```bash
nova policy capture-level set --level forensic
# Valid level 'forensic'. Nothing was saved; to use it, export it:
#   export NOVA_CAPTURE_LEVEL=forensic
# then re-run `nova capture` (or restart `nova serve`).
```

Valid levels: `minimal`, `standard` (default), `forensic`, `air_gapped`.

**What a level changes today** (verified 2026-10-22 against the code and a capture of
`examples/blackbox_demo` at each level):

| Level | Works today | Not implemented |
|---|---|---|
| `minimal` | Same behaviour as `standard`. | **Planned:** a metadata-only capture with no model IDs or tool names. The field allowlist exists in `policies/capture_level.py` but no capture path applies it. |
| `standard` | Adapter, tool-hook and record-façade paths keep digests, not payloads. OTLP trace ingest on `nova serve` keeps span structure and keyed digests and withholds message content. | **Planned:** redacted model-call content. Wire-level model-call capture (`model-calls.jsonl`) stores full prompts and responses at this level, as at every level. |
| `forensic` | Adapter, tool-hook and record-façade paths also keep payloads (tool arguments and results, state dicts, document text), which mocked replay of those calls needs. OTLP trace ingest also stores message content. Anthropic SDK capture also stores reply blocks other than `text` and `tool_use`, including `thinking` text and signatures (**experimental**; read when the run starts). `aiohttp` model-call response bodies are stored, so mocked replay can serve them (**experimental**). | — |
| `air_gapped` | Same as `forensic`, except that Anthropic `thinking` and other reply blocks are not stored (type and count only), nor are `aiohttp` response bodies. No connection to the public Sigstore services: Sigstore signing is refused, verification uses only a cached trust root, and Rekor publishing works only for a private Rekor named in `NOVA_REKOR_URL`. | **Planned:** blocking other external network calls. Nothing else is blocked today. |

The level does **not** reduce what `nova capture` records from model calls: at every level a default
capture stores the full request messages and response text in `model-calls.jsonl` (over `aiohttp`, the request
messages only: its response bodies need `forensic`). Do not rely on a lower capture level to keep prompts out of
a capsule. Anthropic `thinking` and other non-text, non-tool reply blocks are stored only at `forensic`; a block
your code sends back in a later request is recorded with that request at every level.

The dashboard API says the same: `GET /api/policy/capture-level` returns the designed per-tier field
allowlist under `tiers` together with `allowlist_enforced: false` and an `enforcement` map —
`enforcement.<level>.enforced` is `true` only for `forensic` and `air_gapped`, with a one-line `effect`
per level. Read `tiers` as intent, not as what is captured.

**Reference:** `src/novafabric/runners/_pbs.py`, `src/novafabric/runners/_lsf.py`.

---

## nova kg — Capsule Knowledge Graph (v0.17.0, ADR-0067)

Requires: `pip install 'novafabric[scale-kg]'` (kuzu>=0.11.3).

The KG is a **secondary derived artifact** — separate from the per-run lineage graph —
that aggregates observed entity relationships across all captured capsules:
which agents called which models (`CALLS`), which tools they used (`USES_TOOL`),
and which inference endpoints they routed to (`ROUTES_TO`).

**Environment variable:** `NOVA_KG_PATH` — override the default KuzuDB path.

### nova kg init

Initialise the KG schema at the given path.  Idempotent (safe to run multiple times).

```
nova kg init [--path PATH]
```

| Flag | Default | Description |
|---|---|---|
| `--path` | `.nova/kg/nova_kg.kuzu` | KuzuDB path (also reads `NOVA_KG_PATH`) |

```bash
nova kg init --path /data/nova/kg/nova_kg.kuzu
# KG schema initialised at /data/nova/kg/nova_kg.kuzu
```

### nova kg status

Show KG store health, total edge count, and **per-type node counts** in a Rich text
panel. A store whose counts cannot be read (for example one with no schema) is reported
as `error` with the reason, and the command exits 1.

`nova kg status`, `nova kg query` and `nova kg audit` open an existing store
read-only, so they leave its files unchanged. If Kuzu refuses a read-only open for
a reason other than another process holding the lock, they open the store for
writing instead. A `--path` (or `NOVA_KG_PATH`) with no store is an error (exit 1) and
nothing is created. With the default path and no graph yet, `nova kg audit` says there
is nothing to audit and exits 0, while `status` and `query` create an empty store.

```
nova kg status [--path PATH]
```

```bash
nova kg status
# KG store health: ok
#   db_path:    .nova/kg/nova_kg.kuzu
#   edge_count: 1247
#   ┌─ Node counts per layer ──────────────┐
#   │ Node type         │ Count            │
#   │ Agent             │     12           │
#   │ Model             │      4           │
#   │ Tool              │     31           │
#   │ MCPServer         │      3           │
#   │ InferenceEndpoint │      2           │
#   └──────────────────────────────────────┘
```

### nova kg ingest

Ingest events from a capsule directory (or all capsule directories) into the KG.

```
nova kg ingest [CAPSULE_DIR] [--all] [--source local-dir|nats] [--capsule-dir DIR]
               [--path PATH] [--verified/--no-verified]
               [--nats-url URL] [--nats-subject SUBJECT]
```

| Argument / Flag | Description |
|---|---|
| `CAPSULE_DIR` | Path to a single capsule directory (local-dir mode). Omit when using `--all` or `--source nats`. |
| `--all` | Scan and ingest **all** subdirectories under `--capsule-dir` (or `$NOVAFABRIC_CAPSULE_DIR` / `$NOVAFABRIC_HOME/capsules`). |
| `--source local-dir\|nats` | Ingest from capsule files (default) or drain a NATS JetStream subject once and exit. A message that is not UTF-8 JSON is logged and terminated (never redelivered), so it cannot keep the drain from ending. Messages are acknowledged only after their batch is written to the graph; if the write fails, the batch is handed back for redelivery after 30 s, the drain stops and the command exits 1. Delivery is at-least-once: if only part of a batch was written, the redelivery counts that part again. |
| `--capsule-dir DIR` | Base directory to scan when using `--all`. Defaults to `$NOVAFABRIC_CAPSULE_DIR` or `$NOVAFABRIC_HOME/capsules`. |
| `--path` | KuzuDB path (default: `.nova/kg/nova_kg.kuzu`). |
| `--verified` | Mark all events as NovaSeal-verified (sets confidence=1.0). |
| `--nats-url URL` | NATS server URL (used with `--source nats`). |
| `--nats-subject SUBJECT` | NATS JetStream subject to consume (used with `--source nats`). |

**`--source nats` model/tool-call coverage (2026-07-30, [ADR-0220](./decisions.md) follow-up):**
`capture/orchestrator.py`'s real producer now re-emits each locally-captured
model/tool call as a `ModelCallCompleted`/`ModelCallFailed`/
`ToolCallCompleted`/`ToolCallFailed` spool event once the run finishes (no
`*Started` variant — the source data has one record per completed/failed
call, never a separate start event), so this ingestion path produces real
`CALLS`/`USES_TOOL` edges from real NATS traffic — verified end-to-end by
`tests/kg/test_kg.py::test_real_producer_to_kg_pipeline_end_to_end`.
`EndpointRouted` is still never emitted by any producer. `local-dir` and
`--all` read the same underlying `model-calls.jsonl`/`tool-calls.jsonl`
files directly and were unaffected either way.

**What a capsule ingest reads and counts.** `local-dir`, `--all`, `nova serve`'s
`POST /api/kg/ingest` and its auto-ingest loop share one implementation
(`novafabric.kg.capsule_ingest`). It reads `model-calls.jsonl` and `tool-calls.jsonl`
(`events.jsonl` only when neither exists) and never through a link. Capture tool-call
records become `USES_TOOL` (and, for an `mcp-server:tool` name, `SERVED_BY`) edges, with
the same trace-scoped agent proxy (`parent_span_id`) model calls use. `ingested` counts
events that added an edge observation; a malformed or non-object line, or an event with no
usable agent/model/tool, is `skipped`; a present but unreadable event file is reported and
not read. An envelope `payload` that is not an object (a JSON-encoded string, a list) is read
as empty: the event is skipped unless its top-level fields suffice, in every mode including
`--source nats`.

**Re-ingest is idempotent per capsule.** A capsule's events are written as one
contribution keyed by its `run_id` (from `capsule.yaml`; the directory path when there is
none), and ingesting it again replaces that contribution instead of adding to it, so
`--all` twice, or a manual ingest after `nova serve` auto-ingested the same capsule, leaves
every `call_count` unchanged. Two copies of one capsule are one contributor. An edge write the
store refuses is retried by the next write under its own capsule's key, never counted as the
next capsule's contribution (kept in memory: an interrupted run is repaired by re-ingesting
that capsule). `--source
nats` streams events across capsules and still adds. A graph built before this change
holds no contribution records, so its first re-ingest of an old capsule adds once more;
for exact counts, rebuild it (remove the `--path` store and run `nova kg ingest --all`).

**A tampered seal is not the same as no seal (`nova serve`).** `POST /api/kg/ingest`, `POST
/api/kg/ingest-all` and the auto-ingest loop read the capsule's own `.seal` (never a caller's
flag) as one of `absent` (never sealed), `valid` or `invalid` (a `.seal` that exists and fails:
edited after sealing, a damaged or substituted seal, or a `.seal` that is not a plain
directory). Edges count as NovaSeal-verified only for `valid`; both `absent` and `invalid` are
ingested as unverified, so the graph's `confidence` does not tell them apart. They are told
apart in the response and the log: `POST /api/kg/ingest` adds `seal_status`, `tampered` and
`seal_reason` (additive, next to the existing `novaseal_verified`; the reason codes are listed
under *Why a seal failed*) and a note; `ingest-all` adds
`tampered_capsules`; auto-ingest logs a warning naming the capsule. The graph itself records no
per-edge tamper marker (an aggregate edge cannot carry one without a schema change). A valid
seal means the bytes it names are unchanged since sealing; it does not say who signed them.
For ingest a seal counts as `valid` only if it also names the event streams about to be read
(`model-calls.jsonl`, `tool-calls.jsonl` or `events.jsonl`): a stream added after sealing, or a
legacy seal made before evidence digests, is `invalid` (the note says the seal "does not cover
its event streams"; that is not a claim the stream was edited). `ingest-all` skips capsules
an earlier ingest already tracked, so `tampered_capsules` lists only those ingested in that
call. `seal_invalid_runs` (additive, absent when empty) names every directory under the base
holding one of those event files, skipped ones included, whose seal does not verify now. It
checks the 1,000 most recently changed sealed directories and states the rest as
`seal_unchecked_count`. A stream added after sealing, or a legacy seal made before evidence
digests, leaves the seal itself verifying, so such a capsule appears only in
`tampered_capsules`, on the call that ingests it.
`POST /api/kg/ingest` already refuses (HTTP error) a capsule holding a top-level symlink,
a linked `.seal` included. `nova kg ingest` itself takes its verified flag from the
command line and does not read the seal.

```bash
# Single capsule
nova kg ingest ~/.novafabric/capsules/01HXAY7M --path /data/nova/kg/nova_kg.kuzu
# Ingested 42 events (0 skipped) → wrote 7 KG edges to /data/nova/kg/nova_kg.kuzu

# All capsules in the default capsule directory
nova kg ingest --all

# All capsules in a specific directory (e.g. after a nova-testbench run)
nova kg ingest --all --capsule-dir ~/novafabric-data/capsules
# Bulk ingest complete: 57 capsule(s) scanned · 1423 events ingested · 38 KG edges written · 0 skipped · 0 failed

# Drain a NATS JetStream subject once and exit (see known gap above)
nova kg ingest --source nats --nats-url nats://localhost:4222
```

Supported event types (read from `model-calls.jsonl`, `tool-calls.jsonl`, or `events.jsonl`):

| `event_type` | Edge created |
|---|---|
| `ModelCallCompleted`, `ModelCallStarted` | `CALLS` (Agent → Model) |
| `ToolCallCompleted`, `ToolCallStarted` | `USES_TOOL` (Agent → Tool); if `tool_name` contains `:` (MCP format), also `SERVED_BY` (Tool → MCPServer) |
| `EndpointRouted` | `ROUTES_TO` (Agent → InferenceEndpoint); the endpoint node id is the URL without `user:password@`, query string or fragment |

`nova serve` automatically ingests new capsules at the interval set by
`NOVA_KG_INGEST_INTERVAL` (default `60` seconds) without requiring manual
`nova kg ingest` calls.  Use `nova kg ingest --all` (or the dashboard
**Re-ingest All** button) to trigger an immediate bulk ingest without waiting
for the next auto-ingest tick.  Already-ingested directories are tracked in a
SQLite sidecar (`ingest_tracker.db`) that persists across server restarts.

#### The graph in `nova serve`: isolation and recovery

`nova serve` never opens the KuzuDB store itself. Every operation on it, including
auto-ingest and the dashboard's KG views, runs in a short-lived worker process, one
at a time, because a damaged store can end the process that opens it. A request
takes about as long as starting that process, plus the query.

`POST /api/kg/attack-path` and `POST /api/kg/blast-radius` do not use that store.
Each request builds its own temporary graph from the capsule's lineage, queries it in
a worker process of the same kind, one request at a time, and removes it. A worker
that dies or stops responding fails only its own request, with `503` and `KG
unavailable: the graph query gave no result: <reason>`; nothing is paused and the next
request is tried. A query the graph engine refuses (for example a `max_depth` it does
not accept) answers `500` with `Knowledge graph query failed: …`. Neither is ever
answered as "no path" or an empty list.

The dashboard's KG reads open the store read-only, with the same fallback as
[`nova kg status`](#nova-kg-status). Init and ingest, auto-ingest included, open it
for writing: if one of them ends the worker, the graph is off for reads too (see
below for how long).

If a worker dies (while working or while closing the store), stops responding for
five minutes, cannot be started, or cannot open the store, the server pauses the
graph, logs one `Knowledge graph paused` error and keeps serving. The KG routes
answer `503` with `KG unavailable: <reason>`, which says when the next try is. The
server tries again by itself: after 60 seconds, then after each further failure in a
row twice as long; no restart is needed. A try that finishes cleanly ends the streak.
After five failures in a row the server logs `Knowledge graph disabled`, and the
graph stays off until `nova serve` is restarted. A store that another process holds
(for example a running `nova kg ingest`) also answers `503`, but does not count as a
failure and is tried again. Shutting the server down ends the worker too.

The cause of a crash while closing the store in the Kuzu library is not established
(it has not been reproduced with synthetic stores of up to 420 MB). Everything the
worker wrote was committed to the store's log before it closed. If failures keep
happening, recover the store as described below.

To report such a crash, send the server's log and, if you can, the store files. The
log holds the sizes of the store files after each failure and, for a segmentation
fault, the worker's Python stack (written to the server's standard error, so keep
that too). The stack names files, functions and line numbers, not data.

**On 0.114.0, moving the store aside does not fix the crash.** That release opens
the store twice in one process, so a new store can crash the server too. Until you
upgrade, only the `NOVA_KG_PATH` setting at the end of this section avoids it.

To recover from a damaged store without losing data:

1. Stop `nova serve`.
2. Move, do not delete, `nova_kg.kuzu`, `nova_kg.kuzu.wal`, `nova_kg.kuzu.shadow`
   and `ingest_tracker.db*` into a backup folder. The tracker has to move too,
   or the new graph stays empty because every capsule looks already ingested.
3. Run `nova kg init --path <store path>`, start `nova serve`, and let auto-ingest
   (or `nova kg ingest --all`) rebuild the graph from your capsules.

The rebuilt graph holds what the capsules still on disk record. Keep the moved
files: they may hold edges from capsules that no longer exist.

To run the dashboard without the graph and leave the store untouched, point
`NOVA_KG_PATH` at a path that cannot exist:
`NOVA_KG_PATH=/dev/null/kg.kuzu nova serve --experimental`.

### nova kg build-provenance

**Experimental** (SPKG, [ADR-0111](./decisions.md); requires
`pip install novafabric[spkg]`). Map a capsule's `lineage.jsonl` to a W3C **PROV-O** RDF graph — the
canonical semantic layer of the Security & Provenance Knowledge Graph — and SHACL-validate it on the way
out (ADR-0111 R11: invalid provenance facts are rejected). This is the provenance-graph *export* step; to
populate the operational store used by `nova kg detect`, `attack-path`, and `blast-radius`, use
`nova kg build`.

```
nova kg build-provenance CAPSULE_DIR [-o OUTPUT] [--format turtle|nt|json-ld] [--validate/--no-validate]
```

| Argument / Flag | Description |
|---|---|
| `CAPSULE_DIR` | Path to a capsule directory (reads its `lineage.jsonl`). |
| `--output, -o PATH` | Write the RDF graph to this file (default: stdout). |
| `--format` | RDF serialization: `turtle` (default), `nt`, or `json-ld`. |
| `--validate / --no-validate` | SHACL-validate the graph (default on). Exit `1` if invalid facts are found (R11 ingest gate). |

Exit codes: `0` (built, and SHACL-valid when `--validate`), `1` (SHACL validation failed, or the `[spkg]`
extra is not installed), `2` (`lineage.jsonl` is a link, FIFO or directory, or one of its lines is not a
JSON object or has a `source`/`target` that is not an object; the error names the line). The same refusal
applies to `nova kg build`, `detect`, `attack-path` and `blast-radius`, and to their `/api/kg/*` routes
(HTTP 422): no graph is built from only the lines that parsed.

The run's own provenance comes from `capsule.yaml`. A manifest `exit_code` or evidence `size_bytes` that
is not a whole number (`killed`, `1.5`, `.nan`, `true`) is left out of the graph, as an unparseable
timestamp is; it never stops the command or gets rounded.

```bash
nova kg build-provenance ~/.novafabric/capsules/01HXAY7M
# ✓ SHACL-valid: 7 PROV-O triples from 01HXAY7M
# @prefix nf: <https://novafabric.io/ns/spkg#> . …

nova kg build-provenance ~/.novafabric/capsules/01HXAY7M -o prov.ttl --format turtle
```

Findings emitted by `nova kg detect` must map to a MITRE ATT&CK technique and/or a D3FEND
countermeasure — a raw anomaly score alone is rejected by the `nf:FindingShape` SHACL constraint
(ADR-0111 R2).

### nova kg build

**Experimental** (SPKG, [ADR-0111](./decisions.md); requires
`pip install novafabric[spkg]`). Build **both** SPKG layers for a capsule: the canonical W3C **PROV-O**
RDF (SHACL-gated) and the operational **KùzuDB labeled-property graph** (LPG) that powers attack-path /
blast-radius traversal. The canonical layer is validated first (ADR-0111 R11) — on failure nothing is
written to the operational store; the LPG is then rebuilt from the same capsule, so it holds no state not
derivable from a capsule (R4). Where `build-provenance` *exports* the RDF, `build` *populates the stores*.

```
nova kg build CAPSULE_DIR [--path KG_PATH] [--validate/--no-validate]
```

| Argument / Flag | Description |
|---|---|
| `CAPSULE_DIR` | Path to a capsule directory (reads its `lineage.jsonl`). |
| `--path` | KùzuDB path for the SPKG operational graph, separate from the Capsule KG (default: `.nova/kg/spkg.kuzu`; env `NOVA_SPKG_PATH`). |
| `--validate / --no-validate` | SHACL-gate the canonical layer before writing the LPG (default on). Exit `1` if invalid facts are found (R11). |

Exit codes: `0` (both layers built), `1` (SHACL validation failed, or the `[spkg]` extra is not installed),
`2` (an unusable `lineage.jsonl` or line, as for `build-provenance`; no edge is written).

```bash
nova kg build ~/.novafabric/capsules/01HXAY7M
# ✓ SPKG built from 01HXAY7M (SHACL-valid): 7 PROV-O triples · 3 LPG edges → .nova/kg/spkg.kuzu
```

### nova kg detect

**Experimental** (SPKG, [ADR-0111](./decisions.md)). Rank a
capsule's most **anomalous lineage edges** with an unsupervised, label-free structural outlier detector:
it learns the fleet's own edge distribution (from `--baseline` capsules, or the target itself) and flags
edges with high combined surprisal (rare edge-type / entity / kind-triple). Every reported edge carries a
MITRE ATT&CK technique (ADR-0111 R2 — never a bare score). This is the dependency-free SP-2 baseline; the
PyGOD/TGN GNN detector is a later, resource-gated upgrade. **Needs no optional extra** (the detector is
pure standard-library).

```
nova kg detect CAPSULE_DIR [--baseline DIR ...] [--top/-k K] [--json] [-o OUTPUT]
```

| Argument / Flag | Description |
|---|---|
| `CAPSULE_DIR` | Capsule directory to score (reads its `lineage.jsonl`). |
| `--baseline DIR` | Capsule dir(s) to learn "normal" from — repeatable. Default: self-baseline on the target. |
| `--top, -k` | Number of most-anomalous edges to report (default 5). |
| `--json` | Emit schema-valid `AnomalyFinding` records instead of the table. |
| `--output, -o PATH` | Write findings JSON here (with `--json`). |

Exit code `0` (an anomaly scan is informational — a finding is not a failure).

```bash
nova kg detect ~/.novafabric/capsules/01HXAY7M -k 10
# SPKG anomaly scan — 01HXAY7M (top 10, self-baseline)  → ranked table with ATT&CK column

nova kg detect suspect/ --baseline normal-week-1/ --baseline normal-week-2/ --json -o findings.json
```

### nova kg attack-path

**Experimental** (SPKG, [ADR-0111](./decisions.md); requires
`pip install novafabric[spkg]`). Build the operational graph from a capsule's lineage, then run a bounded
**shortest-path** query between two entities (UC2 lateral-movement). Entities are `kind:ref` pairs, e.g.
`run:attacker`, `dataset:aws_credentials`. Informational — exit `0` whether or not a path exists.

```
nova kg attack-path CAPSULE_DIR --from KIND:REF --to KIND:REF [--max-depth N]
```

| Argument / Flag | Description |
|---|---|
| `CAPSULE_DIR` | Capsule directory whose `lineage.jsonl` builds the SPKG graph. |
| `--from KIND:REF` | Source entity, e.g. `run:attacker`. Required. |
| `--to KIND:REF` | Target entity, e.g. `dataset:aws_credentials`. Required. |
| `--max-depth N` | Maximum path length to search (default: `6`). |

```bash
nova kg attack-path ~/.novafabric/capsules/01HXAY7M \
  --from run:attacker --to dataset:aws_credentials
# ⚠ Attack path found: run:attacker → … → dataset:aws_credentials in 3 hop(s)

nova kg attack-path ~/.novafabric/capsules/01HXAY7M \
  --from agent:a1 --to artifact:report.md --max-depth 4
# ✓ No attack path from agent:a1 to artifact:report.md within 4 hop(s)
```

### nova kg blast-radius

**Experimental** (SPKG, [ADR-0111](./decisions.md); requires
`pip install novafabric[spkg]`). Build the operational graph from a capsule's lineage, then traverse the
**impact / blast radius** of an entity (UC3 supply-chain propagation). `--downstream` (default) lists
everything reachable *from* the entity — e.g. every run and artifact a poisoned model touched;
`--upstream` lists the entity's provenance instead. Prints a Rich table of affected entities (kind, ref).

```
nova kg blast-radius CAPSULE_DIR --entity KIND:REF [--downstream|--upstream] [--max-depth N]
```

| Argument / Flag | Description |
|---|---|
| `CAPSULE_DIR` | Capsule directory whose `lineage.jsonl` builds the SPKG graph. |
| `--entity KIND:REF` | Entity to analyse, e.g. `model:poisoned-model`. Required. |
| `--downstream / --upstream` | `--downstream` (default): what this entity affects (blast radius, UC3). `--upstream`: what influenced it (provenance). |
| `--max-depth N` | Maximum traversal depth (default: `6`). |

```bash
# What did the poisoned model touch? (downstream / impact)
nova kg blast-radius ~/.novafabric/capsules/01HXAY7M --entity model:poisoned-model

# Where did this artifact come from? (upstream / provenance)
nova kg blast-radius ~/.novafabric/capsules/01HXAY7M --entity artifact:report.md --upstream
```

### nova kg query

Query models and tools called by a specific agent.

```
nova kg query AGENT_ID [--path PATH] [--output json|text]
```

```bash
nova kg query my-agent --output json
# {
#   "agent_id": "my-agent",
#   "models": [
#     {"model_id": "gpt-4o", "provider": "openai", "call_count": 42, "confidence": 1.0}
#   ],
#   "tools": [
#     {"tool_id": "read_file", "tool_name": "read_file", "call_count": 18, "confidence": 0.0}
#   ],
#   "mcp_servers": [
#     {"server_id": "filesystem", "server_name": "filesystem", "call_count": 18}
#   ]
# }
```

The `mcp_servers` key lists MCPServer nodes reachable via the 2-hop path
`Agent → Tool → MCPServer`.  Empty when no MCP-namespaced tool calls were recorded.

**Reference:** `src/novafabric/kg/`, ADR-0067 ([index](./decisions.md)).

### nova kg audit

Check KG store health: node/edge counts, orphaned edges, and zero-call-count
anomalies.

```
nova kg audit [--path PATH] [--output json|text]
```

| Flag | Default | Description |
|---|---|---|
| `--path` | `.nova/kg/nova_kg.kuzu` | KuzuDB path (also reads `NOVA_KG_PATH`) |
| `--output`, `-o` | `text` | Output format: `text` (Rich) or `json` |

```bash
nova kg audit
# KG store health: ok
#   node_agent_count: 12
#   node_model_count: 4
#   edge_calls_count: 88
#   No issues detected.

nova kg audit --output json
```

Exit code 0 = no issues.  Exit code 1 = issues detected.

### GET /api/kg/topology (dashboard API)

Returns all KG nodes and edges for multi-layer topology visualization.  Requires `nova
serve` to be running with a KG store already initialised.

```
GET /api/kg/topology?max_nodes=500
Authorization: Bearer <token>
```

Response includes:
- `nodes` — array of `{id, type, name?, provider?, url?}` for all 5 node types (Agent, Model, MCPServer, Tool, InferenceEndpoint)
- `edges` — array of `{src, src_type, dst, dst_type, edge_type, call_count, confidence}` for CALLS / USES_TOOL / SERVED_BY / ROUTES_TO
- `node_counts` — per-type totals `{Agent: N, Model: N, MCPServer: N, Tool: N, InferenceEndpoint: N}`
- `edge_counts` — per-type totals

Used by the KGTab dashboard panel (Multi-Layer Topology section, lazy-loaded on demand).
Response is cached for 30 seconds per serve process.

### GET /api/kg/entity-queue (dashboard API)

Return all pending `ReviewItem` records from the Tier-3 human review queue. Requires `nova serve`.

```
GET /api/kg/entity-queue
GET /api/kg/entity-queue/stats
POST /api/kg/entity-queue/{item_id}/approve
POST /api/kg/entity-queue/{item_id}/reject
```

`GET /api/kg/entity-queue` returns `{ ok, count, items[] }` where each item has `item_id`, `candidate_name`, `entity_type`, `context_run_id`, `confidence`, `reason`, `status`, `created_at`.

`GET /api/kg/entity-queue/stats` returns `{ ok, pending, approved, rejected }`.

`POST .../approve` body: `{ "canonical": "resolved-entity-id" }`.
`POST .../reject` needs no body.
Both record `resolved_by` as `serve:<token fingerprint>`; a `resolved_by` in the body is ignored.
Both answer **404** when no pending item has this id (unknown, or already resolved).

Used by the KGTab **Entity Review Queue** panel in the dashboard (v0.31.0).

### GET /api/kg/aliases (dashboard API)

List or register KG alias-table entries. Requires `nova serve` to be running.

```
GET  /api/kg/aliases[?canonical=<id>]   # list all; optional canonical filter
POST /api/kg/aliases                     # register an alias
```

POST body: `{ "alias": "gpt4", "canonical": "openai/gpt-4", "entity_type": "model" }`
Optional POST fields: `confidence` (float, default `1.0`), `registered_by` (string, default `"api"`).

Used by the KGTab **KG Alias Management** panel in the dashboard.

### nova kg alias list

List all aliases registered for a canonical entity name in the Tier-2 alias
table (SQLite-backed, no KuzuDB dependency required).

```
nova kg alias list CANONICAL [--alias-db PATH] [--output json|text]
```

| Argument / Flag | Default | Env var | Description |
|---|---|---|---|
| `CANONICAL` | _(required)_ | — | Canonical entity name to look up |
| `--alias-db` | `.nova/kg/alias.db` | `NOVA_KG_ALIAS_DB` | SQLite path for the alias table |
| `--output`, `-o` | `text` | — | Output format: `text` (Rich table) or `json` |

```bash
nova kg alias list gpt-4o
# Aliases for 'gpt-4o':
#  Alias          Entity Type  Confidence  Source   Created At
#  openai/gpt-4o  model        1.000       manual   2026-05-10T…
```

### nova kg alias register

Manually register an alias → canonical mapping in the Tier-2 alias table.

```
nova kg alias register ALIAS CANONICAL [--type model|agent|tool|endpoint|mcp_server]
    [--confidence FLOAT] [--alias-db PATH]
```

| Argument / Flag | Default | Description |
|---|---|---|
| `ALIAS` | _(required)_ | Alias form seen in capsule event payloads |
| `CANONICAL` | _(required)_ | Canonical entity name to map to |
| `--type`, `-t` | `model` | Entity type: `model`, `agent`, `tool`, `endpoint`, or `mcp_server` |
| `--confidence`, `-c` | `1.0` | Confidence score (0.0–1.0) |
| `--alias-db` | `.nova/kg/alias.db` | SQLite path for the alias table |

```bash
nova kg alias register "openai/gpt-4o" "gpt-4o" --type model --confidence 1.0
# Registered: 'openai/gpt-4o' → 'gpt-4o' (type=model, confidence=1.000)

nova kg alias register "filesystem" "nova-mcp-filesystem" --type mcp_server
# Registered: 'filesystem' → 'nova-mcp-filesystem' (type=mcp_server, confidence=1.000)
```

### nova kg entity-queue list

List all pending review items in the Tier-3 entity human review queue
(SQLite-backed).

```
nova kg entity-queue list [--queue-db PATH] [--output json|text]
```

| Flag | Default | Env var | Description |
|---|---|---|---|
| `--queue-db` | `.nova/kg/review_queue.db` | `NOVA_KG_QUEUE_DB` | SQLite path for the review queue |
| `--output`, `-o` | `text` | — | Output format: `text` (Rich table) or `json` |

```bash
nova kg entity-queue list
# Entity Review Queue (2 pending)
#  Item ID  Alias       Type   Suggested Canonical  Confidence  Created At
#  uuid-…   my-agent    agent  my-agent-v2          0.720       2026-05-15T…
```

### nova kg entity-queue approve

Approve a review item and assign its canonical name.

```
nova kg entity-queue approve ITEM_ID --canonical NAME [--by REVIEWER]
    [--queue-db PATH]
```

| Argument / Flag | Default | Description |
|---|---|---|
| `ITEM_ID` | _(required)_ | UUID of the review item to approve |
| `--canonical`, `-c` | _(required)_ | Canonical name to assign |
| `--by` | `cli` | Reviewer identifier (name or user ID) |
| `--queue-db` | `.nova/kg/review_queue.db` | SQLite path for the review queue |

```bash
nova kg entity-queue approve e3f9… --canonical "my-agent-v2" --by alice
# Approved: e3f9… → canonical='my-agent-v2' (resolved_by='alice')
```

An unknown `ITEM_ID`, or one that was already approved or rejected, changes nothing:
the command prints `not found or already resolved` and exits 1.

### nova kg entity-queue reject

Reject a review item without assigning a canonical name.

```
nova kg entity-queue reject ITEM_ID [--by REVIEWER] [--queue-db PATH]
```

| Argument / Flag | Default | Description |
|---|---|---|
| `ITEM_ID` | _(required)_ | UUID of the review item to reject |
| `--by` | `cli` | Reviewer identifier (name or user ID) |
| `--queue-db` | `.nova/kg/review_queue.db` | SQLite path for the review queue |

```bash
nova kg entity-queue reject e3f9… --by alice
# Rejected: e3f9… (resolved_by='alice')
```

As with `approve`, an unknown or already resolved `ITEM_ID` exits 1.

### nova kg entity-queue stats

Show pending / approved / rejected counts for the entity review queue.

```
nova kg entity-queue stats [--queue-db PATH] [--output json|text]
```

| Flag | Default | Env var | Description |
|---|---|---|---|
| `--queue-db` | `.nova/kg/review_queue.db` | `NOVA_KG_QUEUE_DB` | SQLite path for the review queue |
| `--output`, `-o` | `text` | — | Output format: `text` or `json` |

```bash
nova kg entity-queue stats
# Entity Review Queue Stats
#   pending:  3
#   approved: 18
#   rejected: 2

nova kg entity-queue stats --output json
# {"pending": 3, "approved": 18, "rejected": 2}
```

---

## Framework Adapters (v0.26.0)

Drop-in capture adapters for four additional AI frameworks. Each adapter uses the
SDK's own native extensibility interface (ADR-0078) rather than wrapping the executor.
All framework packages are optional extras.

**Capsule finalization (since v0.105.0).** Every adapter below, and the
`@agent` decorator, finalizes its capsule through the same code as `nova capture`
(`capture/finalize.py`): secret scan, manifest redaction, ADR-0009 residual pass,
`lineage.jsonl`, ADR-0251 `evidence_digests`, the manifest gate, and a NovaSeal
seal when a signing profile exists (opt-in, ADR-0301) — so `nova verify <capsule>`
works on an adapter capsule. `--masker` maskers are a `nova capture` option and do
not run in-process. Finalization never fails the framework call: on a failure, a
gate refusal or a failed seal the capsule is left unsealed and
`metadata.finalization_error` records why.

### Where adapter capsules land, and how to refer to them

Every adapter writes to the `data_dir` it is given. With none it writes to
`$NOVAFABRIC_HOME/runs/<run-id>/` when `NOVAFABRIC_HOME` is set, otherwise to
`./.novafabric/runs/<run-id>/` under the working directory — the documented
SDK/adapter default, which is **not** the `nova capture` store
(`$NOVAFABRIC_CAPSULE_DIR`, default `~/.novafabric/capsules/`).

```bash
# Always works: the capsule path
nova replay .novafabric/runs/01HXAY7M5JZ8R7K4P9DPBYK2WX/ --mode forensic

# Since v0.105.0: the bare run id works too
nova replay 01HXAY7M5JZ8R7K4P9DPBYK2WX --mode forensic
nova diff 01HXAY7M5JZ8R7K4P9DPBYK2WX 01HXB2Q9W3N4K5M6P7R8S9T0VW
nova validate 01HXAY7M5JZ8R7K4P9DPBYK2WX
```

A bare run id is looked up in at most three directories, in order: the capture store,
`$NOVAFABRIC_HOME/runs/`, `./.novafabric/runs/` (de-duplicated; never a filesystem
search). A hit outside the capture store prints `note: run <id> found in <dir> …` on
stderr, so `--output-format json` stdout stays clean. An id present in more than one of
them is an error listing every path — pass the capsule path to choose. A command's own
`--capsule-dir` option, where it has one, restricts the lookup to that directory.
v0.104.0 and earlier resolve a bare id in the capture store only, so there use the path.

### Replaying an adapter capsule (experimental, new in v0.109.0 — ADR-0306 open question 7)

Every adapter in this section, and the `@agent` decorator, records how its **process**
was started in the capsule's `process_invocation` facet
(`novafabric.capture.process_invocation`). `command` keeps the `@framework:name` label
and `capture_mode` stays `sdk-decorator`.

| Field | Recorded |
|---|---|
| `argv` | `sys.executable`, then `sys.orig_argv[1:]` as given; the home directory as `~`; the manifest redaction pass applies |
| `entry_kind`, `entry` | `script` (path as typed), `module` (`-m` name), `code` (`-c` source), or `interactive` / `stdin` / `unknown` |
| `entry_file`, `entry_sha256` | the `__main__` file and its SHA-256 (script and module) |
| `cwd`, `stdin_isatty` | working directory at the adapter run; whether stdin was a terminal |
| `adapter_run_ordinal` | 1 for the process's first adapter run, 2 for the second, … |
| `host_modules` | loaded modules that mark a harness host (`ipykernel`, `_pytest`, `execnet`, `streamlit`) |

No environment-variable names or values are added. `nova replay --mode mocked` (and
`--mode intervention`) re-run `argv` in the recorded `cwd`, with stdin closed and the
same model/tool serving as a `nova capture` capsule, only when every guard passes;
otherwise the replay is refused before anything runs (`status: aborted`,
`error.type: CapsuleNotReplayable`, exit 1) and `error.guard` names the guard:
`facet_malformed`, `entry_not_reproducible` (REPL, stdin program, rewritten `sys.argv`,
frozen app, directory changed before the run), `long_lived_host` (a notebook kernel,
`pytest`, `uvicorn`, `gunicorn`, `hypercorn`, `streamlit`, `celery`, `jupyter`,
`ipython` entry, or a harness module loaded), `argv_redacted`, `not_first_adapter_run`,
`entry_file_missing`, `entry_changed`, `entry_not_verifiable`. `--dry-run` prints the
command, working directory and stdin it would use. A server replay, `nova serve` exact replay and the
dashboard's Replay workspace read no entry file and report a `script` or `module`
invocation as `entry_not_verifiable`.

```bash
python agent.py fixtures/snippet_a.py          # LangGraph wrap() writes the capsule
nova replay .novafabric/runs/<run-id>/ --dry-run   # shows: Command (the recorded process invocation …)
nova replay .novafabric/runs/<run-id>/             # re-runs it, model calls served
```

In the re-run process the adapters write no capsule and report each adapter run to the
replay; a process that makes more or fewer runs than recorded diverges
(`adapter_run_count_mismatch`, `replay_contract.adapter_runs_expected` /
`adapter_runs_observed`). The verdict's `exit_code` check compares the framework call's
recorded outcome, not the process exit code; `stdout_sha256` is not compared (an adapter
records no process output), so the verdict is at best `not_compared`. Not covered:
model calls the process makes outside the adapter run (they diverge, fail closed);
modules the entry file imports (only the entry file is digested); a script that starts
a server in-process (stopped by the 600 s timeout); a low-entropy secret in an argument
(not detected by the redaction pass). A capsule written before this change has no facet
and is refused with the same message as before. Tested end to end with LangGraph only.

### OpenAI Agents SDK adapter (E-5)

```python
# Install: pip install 'novafabric[openai-agents]'
from novafabric.adapters.openai_agents import register

# Call once at startup before any agent runs
register()

# All subsequent Runner.run() calls are captured as nova capsules
result = await Runner.run(agent, "hello")
```

The adapter registers a `NovaCapsuleTracingProcessor` via `add_trace_processor()`.
Each trace produces one capsule in the adapter default directory (`$NOVAFABRIC_HOME/runs/`, or `./.novafabric/runs/` when `NOVAFABRIC_HOME` is unset). `capture_mode` is
`sdk-decorator` and `command` is a `@openai-agents:<workflow>` label (the trace's `RunConfig.workflow_name`), so `nova replay --mode mocked` refuses the capsule (`CapsuleNotReplayable`) unless it is re-run only from the process invocation the adapter also records, when every replay guard passes (experimental, ADR-0306 Q7; see *Replaying an adapter capsule* below).
The capsule's `status` follows the SDK's own span errors. An error on an **agent** span — where the SDK records
`Max turns exceeded`, `Guardrail tripwire triggered` and an exception escaping the agent — makes it `failure` with
`exit_code: 1` and `error: {type: AgentRunError, message}` (the SDK's span message, never its `data`). An error on any
other span, such as a tool error fed back to the model, leaves the run `success` and is counted in
`metadata.span_errors` by span type. A cancelled run (a timeout, `result.cancel()`) puts no error on any
span and is recorded `partial` with `metadata.partial_reason: cancelled` (works today).

Top-level alias: `from novafabric.adapters import register_openai_agents`

#### Agents SDK tool seam — record and serve function-tool calls (experimental)

**Status: experimental** (ADR-0306 slice 3; since v0.106.0). `register()`
above records traces but its capsules cannot be replayed. A separate helper,
`wrap_tools`, makes function-tool calls replayable offline. It does nothing on its own:
run the script under `nova capture python …`, then replay the capsule with `nova replay`
(mocked).

```python
from agents import Agent, function_tool
from novafabric.adapters.openai_agents import wrap_tools

@function_tool
def lookup_order(order_id: str) -> dict: ...

agent = Agent(
    name="support",
    tools=wrap_tools([lookup_order], {"lookup_order": "read-only"}),
)
```

```bash
nova capture -- python agent.py      # NOVA_CAPTURE_LEVEL=forensic to keep payloads
nova replay <run-id>                 # tool bodies do not run; results come from the capsule
```

- **No documented SDK hook.** Unlike ADK, the Agents SDK offers no way to skip a tool.
  `wrap_tools` returns a *copy* of each `FunctionTool` whose `on_invoke_tool` consults
  NovaFabric first — an **undocumented seam**, verified against `openai-agents` 0.17.x
  for `Runner.run`, `Runner.run_streamed`, parallel tool calls, `Agent.clone` and
  `Agent.as_tool`; `needs_approval` still interrupts a run before it, and a callable
  `needs_approval` gets the same answer as for the unwrapped tool: the copy's invoker is
  still an instance of the SDK's invoker class, so the SDK still prepares and compares the
  arguments and requires approval when validation changes them (checked against
  `openai-agents` 0.24.0). If the seam cannot be built that way, a tool with a callable
  `needs_approval` is returned unwrapped, with a warning, so its approval checks hold. A different SDK
  release may break it. Function tools not passed through `wrap_tools` are observed and
  served by a separate seam (experimental, new in v0.109.0; see *LangChain tools and OpenAI
  Agents function tools not passed through `wrap_tools`* under `nova replay`). Hosted
  tools and MCP servers pass through unchanged.
- **Under `nova capture`** each call writes one `tool-calls.jsonl` record
  (`transport: python`, `io.novafabric.tool_surface: openai.agents.tool`, the model's
  `io.novafabric.openai_agents_call_id`). Arguments and the result are kept only at the
  `forensic`/`air_gapped` capture level; otherwise only after-redaction digests are kept
  and replay refuses the call with a re-capture hint. The SDK turns a tool exception into a
  model-visible error string, and that string is what is recorded. Arguments the seam
  cannot canonicalise (invalid JSON, not an object, or nested too deeply to walk) are
  recorded not servable with the reason; the call still goes to the SDK, which handles
  the input exactly as it would without NovaFabric.
- **Under a mocked `nova replay`** the recorded result is returned and the tool body never
  runs. An unmatched call, or one whose record is not servable (non-JSON result, a raised
  error), is refused before the tool runs and the replay fails (`tool_call_unmatched` / `tool_result_not_servable`) even if
  the workload catches the error, which the SDK re-raises as `UserError`. `--permissive`
  runs an unmatched call live only when an `--allow-*` flag permits the class declared in
  `wrap_tools` (default `unknown`), and `replay.yaml` `tool_overrides` hold as on the other
  tool surfaces.
- **An agent used as a tool (`Agent.as_tool`)**, and any function tool whose body made
  model or tool calls (experimental, new in v0.109.0, ADR-0306 r3c), is served like a nested
  `record.tool` boundary: the sub-agent never runs, and the model and tool calls recorded
  inside the call are consumed as covered (`model_calls_covered` /
  `tool_calls_covered`). Agent tools are recorded whether or not they went through
  `wrap_tools`. An agent tool whose sub-run does more than return its value is recorded
  **not servable**, with a reason naming why: it sets `on_stream`, `hooks`, `session`,
  `previous_response_id` or `conversation_id`, or its sub-run paused for approval (or
  resumed one). These options are read from the SDK's private `_run_agent_impl` closure
  and agent-tool state store (checked against `openai-agents` 0.24.0 only); when they
  cannot be read, the call is not servable. Before r3c an unwrapped agent tool was not
  recorded and its sub-agent ran with its own calls served; now an unservable one makes a
  strict replay refuse up front (`ToolSurfaceNotServed`).
- **Outside capture and replay** a wrapped tool behaves like the original.
- A function declared with `novafabric.capture.record.tool` is already a boundary of its
  own, so the seam steps aside for it.
- **Only `nova capture python …` capsules can be replayed**, as for ADK (ADR-0306 open
  question 7). The LangChain / LangGraph seam is described under §LangGraph adapter; the
  other framework seams (Pydantic AI, LlamaIndex, CrewAI) are **planned**.

### Google ADK adapter (E-6)

```python
# Install: pip install 'novafabric[google-adk]'
from novafabric.adapters.google_adk import make_plugin
from google.adk.runners import Runner

runner = Runner(
    agent=my_agent,
    session_service=svc,
    plugins=[make_plugin()],
)
```

The adapter implements `before_run_callback` and `after_run_callback` on a
`NovaAdkPlugin` instance. `capture_mode` is `sdk-decorator` and `command` is an `@google-adk:…` label, so `nova replay --mode mocked` refuses the capsule (`CapsuleNotReplayable`) unless it is re-run only from the process invocation the adapter also records, when every replay guard passes (experimental, ADR-0306 Q7; see *Replaying an adapter capsule* below).

Top-level alias: `from novafabric.adapters import make_google_adk_plugin`

#### ADK tool plugin — record and serve ADK tool calls (experimental)

**Status: experimental** (ADR-0306 slice 3; since v0.106.0). A second,
separate plugin makes ADK tool calls replayable offline. It does nothing on its own:
run the script under `nova capture python …`, then replay the capsule with
`nova replay` (mocked).

```python
from google.adk.runners import Runner
from novafabric.adapters.google_adk import make_tool_plugin

runner = Runner(
    agent=my_agent,
    session_service=svc,
    # FIRST in the list: ADK stops at the first plugin that answers a callback.
    plugins=[make_tool_plugin({"lookup_order": "read-only"})],
)
```

```bash
nova capture -- python agent.py      # NOVA_CAPTURE_LEVEL=forensic to keep payloads
nova replay <run-id>                 # ADK tool bodies do not run; results come from the capsule
```

- **Under `nova capture`** each ADK tool call writes one `tool-calls.jsonl` record
  (`transport: python`, `io.novafabric.tool_surface: google.adk.tool`, the model's
  `io.novafabric.adk_function_call_id`). Arguments and the result are kept only at the
  `forensic`/`air_gapped` capture level; otherwise only after-redaction digests are kept
  and replay refuses the call with a re-capture hint. A call whose arguments or result
  cannot be encoded at all (for example an int beyond Python's 4300-digit limit) still
  gets a record: names, timing and status only, marked not servable with the reason. This
  holds for the OpenAI Agents and LangChain seams too.
- **Under a mocked `nova replay`** the plugin's `before_tool_callback` returns the
  recorded result — the way ADK documents to skip a tool — so the tool body never runs.
  An unmatched call, or one whose record is not servable (the tool raised, changed
  `tool_context.actions`, or is long-running), is refused before the tool runs; the replay fails (`tool_call_unmatched` /
  `tool_result_not_servable`) even if the workload catches the error, which ADK wraps in
  `RuntimeError`. `--permissive` runs an unmatched call live only when an `--allow-*`
  flag permits the class declared in `make_tool_plugin` (default `unknown`), and
  `replay.yaml` `tool_overrides` hold as on the other tool surfaces.
- **A tool whose body made model or tool calls** — an `AgentTool` running a sub-agent
  (experimental, new in v0.109.0, ADR-0306 r3c) — is served like a nested `record.tool`
  boundary: the sub-agent never runs, and the model and tool calls recorded inside the
  call are consumed as covered (`model_calls_covered` / `tool_calls_covered`).
  `AgentTool` hands its sub-runner the parent's plugins by default
  (`include_plugins=True`), so the sub-agent's tool calls are recorded inside the call;
  an `AgentTool` that forwards a state change (`tool_context.actions`) stays not servable.
- **Outside capture and replay** every callback returns `None`.
- The plugin steps aside for ADK `McpTool`s (the MCP surface already serves them) and
  for functions declared with `novafabric.capture.record.tool`.
- **A `make_plugin()` capsule is replayed only from its recorded process invocation.**
  Its `command` is a pseudo-command; mocked replay re-runs the process invocation the
  adapter also records when every guard passes, and refuses it otherwise
  (`CapsuleNotReplayable`; ADR-0306 open question 7, experimental, not tested end to end
  for ADK). Use one
  plugin or the other per run, not both: under `nova capture`, `make_plugin()` files
  the run into its own adapter capsule.

### AWS Bedrock AgentCore adapter (E-7)

```python
# Install: pip install 'novafabric[bedrock-agentcore]'
import boto3
from novafabric.adapters.bedrock_agentcore import wrap_client

client = wrap_client(
    boto3.client("bedrock-agent-runtime", region_name="us-east-1")
)
response = client.invoke_agent(
    agentId="my-agent", agentAliasId="TSTALIASID",
    sessionId="session-1", inputText="hello"
)
for event in response["completion"]:
    if "chunk" in event:
        print(event["chunk"]["bytes"].decode())
```

The adapter wraps `invoke_agent()` and passes the `completion` EventStream through unchanged.
Each trace part it carries (with `enableTrace=True`) becomes one record in
`bedrock-traces.jsonl`, one per `Trace` kind present (orchestration, pre-/post-processing,
routing classifier, custom orchestration, guardrail, failure). A record holds the agent
identifiers and event time plus the trace body at the `forensic` capture level, or only its
`sha256` digest otherwise: an orchestration trace contains the full model prompt. The
manifest points at the file (`extensions."com.amazonaws.bedrock".traces_ref`) only when
one was written, and it never copies `inputText`. A trace that cannot be written (a full
disk, say) does not interrupt the stream: `metadata.dropped_traces` counts the events whose
trace is missing. The capsule closes when the stream ends:
`success` when exhausted, `failure` when it raises (e.g. throttling; the exception still
reaches you) or when `invoke_agent` itself fails, and `partial` (`metadata.partial_reason:
abandoned`) when you stop reading, close it, or drop it unread.
`capture_mode` is `sdk-decorator` and `command` is an `@bedrock-agentcore:…` label, so `nova replay --mode mocked` refuses the capsule (`CapsuleNotReplayable`) unless it is re-run only from the process invocation the adapter also records, when every replay guard passes (experimental, ADR-0306 Q7; see *Replaying an adapter capsule* below).

All non-`invoke_agent` methods are delegated transparently to the underlying client
(`__getattr__` passthrough).

Top-level alias: `from novafabric.adapters import wrap_bedrock_agentcore`

### A2A SDK adapter (E-8)

```python
# Install: pip install 'novafabric[a2a]'
from novafabric.adapters.a2a import make_interceptor
from a2a.client import A2AClient

client = A2AClient(
    base_url="http://my-agent:8080",
    interceptors=[make_interceptor()],
)
result = await client.send_message(agent_card=card, message=msg)
```

The adapter implements `before()` and `after()` on a `NovaA2AInterceptor` instance.
Only `send_message` and `send_message_streaming` calls are captured; other methods
pass through unchanged. `capture_mode` is `sdk-decorator` and `command` is an `@a2a:…` label, so `nova replay --mode mocked` refuses the capsule (`CapsuleNotReplayable`) unless it is re-run only from the process invocation the adapter also records, when every replay guard passes (experimental, ADR-0306 Q7; see *Replaying an adapter capsule* below). Task envelopes are written
to `a2a-tasks.jsonl` inside the capsule.

The task input and result are stored only at the `forensic` and `air_gapped` capture
levels. Below them each entry carries `input_digest` or `result_digest` instead (a
`sha256:` digest of the secret-redacted value; none for a value over 64 KiB), and a
response also records the task `state` when it has one.

One call is one capsule. For `send_message_streaming` every event is appended and the
capsule closes at the final one: a message, or a task that is completed, failed,
canceled, rejected, or waiting for input or authorisation. `status` is `failure` for a
failed or rejected task and `partial` for a canceled one (`metadata.partial_reason:
cancelled`). The SDK calls the interceptor for neither a transport error nor a stream
you stop reading; the capsule is then closed when the calling task ends, as `partial`
with `partial_reason: no_final_response` (or `cancelled` if the task was cancelled).

This implements RFC-0002 §Q4 (full A2A protocol-aware capture), deferred until A2A SDK
reached 1.0 stability.

Top-level alias: `from novafabric.adapters import make_a2a_interceptor`

**Reference:** `src/novafabric/adapters/`, ADR-0078 ([index](./decisions.md)).

## Accountability Spine (experimental, ADRs 0093–0095)

Three research-grounded features for tamper-evident ex-post evidence. All additive and
opt-in; none is a third top-level format ([ADR-0034](./decisions.md)). The
architecture note behind it is in the maintainers' internal design notes and is
not published.

### LangGraph adapter

```python
# Install the framework: pip install langgraph
from novafabric.adapters.langgraph import wrap

graph = wrap(builder.compile(), run_name="my-workflow")
result = graph.invoke({"messages": ["hi"]})
for chunk in graph.stream({"messages": ["hi"]}):   # stream_mode="updates" by default
    print(chunk)
```

Unlike the adapters below, `wrap` returns a thin **wrapper** around the compiled graph
rather than patching it in place — keep using the returned object. `invoke`, `ainvoke`,
`stream`, `astream`, `batch`, `abatch`, `batch_as_completed`, `abatch_as_completed`,
`astream_events` (`version="v1"` / `"v2"`), `astream_log`, `transform` and `atransform` each
write one capsule per call; every keyword (`stream_mode`, `subgraphs`,
`version`, `config`, …) passes through to LangGraph unchanged, and so does every chunk.

What each capsule holds: the wire-level model and tool calls made while the graph ran, and
(experimental, ADR-0209) state transitions — for `invoke` / `ainvoke` a start marker plus
one whole-invocation transition; for `stream` / `astream` one transition per yielded chunk,
digest-chained from the input. Digests always; raw state only at the `forensic` /
`air_gapped` capture level. A chunk is digested exactly as `stream_mode` shaped it; its
`agent_id` names the node only for a single-key dict chunk, i.e. under the default
`"updates"` mode.

A batch is **one** capsule for the whole call, not one per input. `batch` / `abatch` record
the same start marker and whole-call transition as `invoke`, over the input and result
lists; `batch_as_completed` / `abatch_as_completed` record one transition per `(index,
output)` item and follow the streaming table below. With `return_exceptions=True`, a
returned exception makes the capsule's `status` `failure` (the first one is in `error`);
your results are unchanged. `astream_events` follows the streaming table and records no
state transitions.

**Streaming (experimental).** LangGraph's `stream` / `astream` are generator functions:
nothing runs until you iterate, and every node runs while you do. The capsule opens when
you call `stream()` / `astream()` and stays open until the stream ends:

| What happened | `status` | `metadata.partial_reason` |
|---|---|---|
| Stream read to the end | `success` | — |
| A node raised mid-stream (the exception still reaches you) | `failure` | — |
| You closed the stream early (`break` + `close()` / `aclose()`), dropped it unread, or a `KeyboardInterrupt` stopped it | `partial` | `abandoned` |
| The task consuming `astream` was cancelled while the graph ran, or an `ainvoke` was cancelled | `partial` | `cancelled` |

A wrapped graph called while another wrapped run is producing — a wrapped subgraph
invoked from inside a node, sync or async — records into the open capsule instead of
opening a second one (LangGraph runs nodes in a context copied from the caller's, which
is how the nested call sees it). Its own state transitions are not recorded, so the outer
digest chain stays intact.

**Runnable wrappers (experimental).** What `with_config`, `with_retry`, `with_fallbacks`,
`with_types`, `with_listeners`, `with_alisteners`, `bind` and `copy` return is captured
too. The capsule is outside the wrapper, so all retry attempts and fallbacks of one call
share one capsule and its `status` is the final outcome. A batch on such a wrapper is one
capsule. `astream_log` and `transform` record no state transitions.

**Composition (experimental).** The wrapper of a compiled graph is a LangChain `Runnable`:
`|`, `pipe`, `pick`, `assign`, `map`, `as_tool` and `add_node` work with it, and the runs
they make are captured. A wrapped graph added as a node of an unwrapped graph writes its
own capsule for that node; the parent still finds it as its subgraph.
`stream_events(version="v3")` and `astream_events(version="v3")` are captured too. This
relies on a private LangGraph method; without it, or on a `with_retry` / `with_fallbacks`
wrapper, the v3 call passes through uncaptured.

**Paused runs (experimental).** A run LangGraph paused (`interrupt()`, `interrupt_before`
or `interrupt_after`) is `partial` with `metadata.partial_reason: interrupted`, in every
method above. This needs a LangGraph that reports graph lifecycle callbacks; a streamed
`__interrupt__` chunk is recognised without them.

Not captured: every graph method not named above passes straight through with no capsule.
Because the capsule opens on the `stream()` call, consume one stream before creating the next: overlapping captures share
the process's wire hooks. Each capsule's `metadata.wire_capture` (ADR-0224) records whether
it overlapped another, and `capture-health.json` counts the calls that could not be given to
one capture. `capture_node_capsules=` is reserved for
per-node child capsules and does nothing today.

Optional: `run_name=` (defaults to `langgraph-run`), `data_dir=`.

Top-level alias: `from novafabric.adapters import wrap_langgraph`

#### LangChain / LangGraph tool seam — record and serve tool calls (experimental)

**Status: experimental** (ADR-0306 slice 3; new in v0.109.0). `wrap()` above records graph
runs, but its capsules cannot be replayed. A separate helper,
`novafabric.adapters.langchain_tools.wrap_tools`, makes LangChain tool calls
replayable offline. It does nothing on its own: run the script under
`nova capture python …`, then replay the capsule with `nova replay` (mocked).

```python
from langchain_core.tools import tool
from langgraph.prebuilt import ToolNode
from novafabric.adapters.langchain_tools import wrap_tools

@tool
def lookup_order(order_id: str) -> dict:
    """Look up an order."""
    ...

tools = wrap_tools([lookup_order], {"lookup_order": "read-only"})
llm = llm.bind_tools(tools)   # the model sees the same tool schema
node = ToolNode(tools)
```

```bash
nova capture -- python agent.py      # NOVA_CAPTURE_LEVEL=forensic to keep payloads
nova replay <run-id>                 # tool bodies do not run; results come from the capsule
```

- **No LangChain hook can answer a call for every caller.** Callbacks
  (`on_tool_start`) only observe; LangGraph's `ToolNode(wrap_tool_call=...)` can
  short-circuit but covers `ToolNode` only. `wrap_tools` therefore returns a *copy* of
  each `BaseTool` (`@tool` functions, `StructuredTool`, `BaseTool` subclasses) whose
  class is a generated subclass of the tool's own class. It overrides `run` / `arun`, to
  note the arguments the model sent and its `tool_call_id`, and the body hooks
  `_run` / `_arun`, to ask NovaFabric before the body runs. A served value is returned
  as the body's result, so LangChain still validates the input, fires the callbacks and
  builds the `ToolMessage`. This is NovaFabric's construction, not a LangChain
  extension point, verified against `langchain-core` 1.8.3 and `langgraph` 1.2.23
  (`langgraph-prebuilt` 1.1.3) for `invoke` / `ainvoke` with a dict or a `ToolCall`,
  sync and async `@tool` functions, a `BaseTool` subclass, and `ToolNode` in sync and
  async graphs (parallel calls, `InjectedState`, `InjectedToolCallId`). Another release
  may bypass it (the tool then runs live in a replay).
- **Tools you did not wrap are recorded and served too** (experimental, new in v0.109.0;
  ADR-0306 r3 amendment). While `nova capture` or a mocked `nova replay` runs, NovaFabric
  also patches `BaseTool.run` / `arun` and the class that defines a tool's `_run` / `_arun`
  (restored afterwards; applied when the workload imports `langchain_core`, which
  NovaFabric never imports itself). Capture writes one record per tool body execution for
  every other `BaseTool`, with `io.novafabric.langchain_tool_seam: observed`,
  `mutation_class: unknown` and the same payload rules (wrapped tools' records say
  `wrap_tools`). Mocked replay treats such a call exactly like a `wrap_tools` tool
  declared `unknown`, with the same matcher, codec and refusals:
  - a matched record with a servable result is **served**: the recorded result is
    returned and the tool body never runs (`tool_calls_mocked`);
  - a capsule whose observed records cannot be served (captured below `forensic`, so no
    result was kept and no later model request echoes it under the recorded digest; a
    recorded failure; a non-JSON result) makes a strict replay **refuse to start**
    (`status: aborted`, `error.type: ToolSurfaceNotServed`, with
    `error.tool_calls_not_served_by_surface`; exit 1, also under `--dry-run`, which lists
    each as `[NOT SERVED] LangChain tool call (<name>)` with its reason and says to capture
    again);
  - a call that matches no record (for instance in a capsule captured before v0.109.0,
    which holds no record of these tools) is refused before its body runs;
  - under `--permissive`, an unservable or unmatched call runs **live** only with
    `--allow-unknown-mutation`; it is counted in `tool_calls_live`,
    `replay_contract.tool_calls_by_surface` and `replay_contract.tool_calls_live_by_tool`,
    the CLI prints one `[LIVE] tool call (langchain_core.tools.BaseTool: <name>)` line per
    tool, a `tool_surface_not_served` warning heads the divergences, and the fidelity
    verdict is never `faithful`;
  - a `replay.yaml` `allow: false` override naming the tool refuses an unservable call
    before its body runs, under `--permissive` too.
  To have the results kept, capture at `NOVA_CAPTURE_LEVEL=forensic`. OpenAI Agents SDK
  function tools you did not wrap are observed and served the same way (see *LangChain
  tools and OpenAI Agents function tools not passed through `wrap_tools`* under
  `nova replay`). Google ADK tools are served only through
  `novafabric.adapters.google_adk.make_tool_plugin`; an ADK tool outside the plugin is
  not observed and runs live.
- **Under `nova capture`** each call writes one `tool-calls.jsonl` record
  (`transport: python`, `io.novafabric.tool_surface: langchain.tool`, the model's
  `io.novafabric.langchain_tool_call_id`). Arguments are the ones the model sent:
  values `ToolNode` injects (state, store, runtime, call id) are left out and named in
  `io.novafabric.ignored_arguments`, so a served call is matched on its arguments alone,
  not on the state it would have seen. Arguments and the body's result are kept only at
  the `forensic` / `air_gapped` capture level; otherwise only after-redaction digests
  are kept and replay refuses the call with a re-capture hint.
- **Under a mocked `nova replay`** the recorded result is returned and the tool body
  never runs. An unmatched call, or one whose record is not servable (the body raised —
  including a `ToolException` LangChain turned into an error message —, or returned a
  non-JSON value such as a `content_and_artifact` tuple; a `ToolMessage` the tool
  returned itself is served when every field is JSON, and so is a LangGraph `Command`
  that can be rebuilt exactly — new in v0.109.0, see below),
  is refused before the tool runs and
  the replay fails (`tool_call_unmatched` / `tool_result_not_servable`) even if the
  workload catches the error. `ToolNode` re-raises the refusal by default; with
  `handle_tool_errors` it becomes an error message to the model, and the replay still
  fails. `--permissive` runs an unmatched call live only when an `--allow-*` flag permits
  the class declared in `wrap_tools` (default `unknown`), and `replay.yaml`
  `tool_overrides` hold as on the other tool surfaces.
- **A tool that returns a LangGraph `Command`** (a state update; experimental,
  new in v0.109.0, ADR-0306 r3b) is recorded as a JSON envelope
  (`io.novafabric.langchain_result_kind: langgraph_command`) and served as a real
  `Command` rebuilt from it, so `ToolNode` and the graph apply the same update and route.
  Served only when `graph` is `None` or a name, `goto` is a node name or a list/tuple of
  them, `resume` is a JSON value, and `update` is a `dict` whose values are JSON values
  or lists of `ToolMessage`s answering this call (each rebuilt with the replayed call's
  `tool_call_id`; a message `id` the tool set is kept). A `Send` in `goto`, an update
  that is a list or a state object, another message type, a message answering another
  call, or a non-JSON value keeps the record not servable, with a reason naming the
  field. Below `forensic` only the envelope's digest is kept and the model never sees
  the `Command`, so the model-request echo cannot recover it: capture at `forensic`.
- **A tool whose body made model or tool calls** (a sub-agent tool, such as deepagents'
  `task`; experimental, new in v0.109.0, ADR-0306 r3b) is served like a nested `record.tool`
  boundary: its body — and so the sub-agent — never runs, and the model and tool calls
  recorded inside it are consumed as covered (`replay_contract.model_calls_covered` /
  `tool_calls_covered`, `covered` in `tool_calls_by_surface`), never left over. A
  nested call capture could not mark (one made from a raw thread) stays unconsumed and
  the strict replay fails. Since ADR-0306 r3c an unservable record written inside a
  call that is certain to be served refuses nothing up front, and `--dry-run` lists it
  as `[COVERED by <tool>]`; see *Calls inside a served tool call* under `nova replay`.
- **Outside capture and replay** a wrapped tool behaves like the original.
- Tools built by `langchain_mcp_adapters` are returned unchanged: their MCP calls are
  already served on the MCP surface. A function declared with
  `novafabric.capture.record.tool` is a boundary of its own and is also left alone.
  Plain functions passed to `ToolNode` are not wrapped (wrap them with `@tool` first).
- **`nova capture python …` capsules, and `wrap()` capsules re-run from their recorded
  process invocation** (ADR-0306 open question 7, experimental): a `wrap()` capsule's
  `command` is the pseudo-command `@langgraph:<run_name>`; mocked replay re-runs the
  recorded `python agent.py …` invocation in its working directory when every guard
  passes, and a tool passed through `wrap_tools` is served there too
  (`test_langgraph_adapter_replay_e2e.py`). See *Replaying an adapter capsule* below.

### LlamaIndex adapter

```python
# Install the framework: pip install llama-index
from novafabric.adapters.llamaindex import wrap_engine

engine = wrap_engine(index.as_query_engine())
response = engine.query("What changed in v2?")
```

Patches the entry-point method **in place** and returns the same object, so existing
references keep working. LlamaIndex has no single entry point across its object types —
a query engine exposes `query`, a chat engine `chat`, an agent `chat` or `run` — so the
wrapper tries an explicit ordered list (`query`, `chat`, `run`) rather than guessing, and
records which one it patched as `metadata.entry_point`. Override with `method=`.

When the detected entry point has an async twin (`aquery` for `query`, `achat` for
`chat`), that is patched too, so async callers are captured. An agent's `run`
(`FunctionAgent`, `AgentWorkflow`, any `Workflow`) returns a `WorkflowHandler` and does
its work in a background task, so the capsule is finished when that run settles, not
when `run` returns — it covers the whole workflow, whether you `await handler` or read
`handler.stream_events()`. This works for both handler shapes: the `asyncio.Future`
of llama-index-workflows 1.x and the plain awaitable of 2.x (the one current
`llama-index-core` installs). A nested call (an `aquery` reached from inside a wrapped
run) records into the capsule already open rather than opening a second one.

**Streaming (experimental).** A chat engine's `stream_chat` and `astream_chat` are
patched alongside `chat`; a query engine built with `streaming=True` streams from
`query` / `aquery` itself. The capsule stays open until the stream ends, and its
`status` says how it ended:

| What happened | `status` | `metadata.partial_reason` |
|---|---|---|
| Query-engine stream (`response_gen`) read to the end | `success` | — |
| Stream raised mid-way (the exception still reaches you) | `failure` | — |
| Query-engine stream closed early, or the response dropped unread | `partial` | `abandoned` |
| Consumer task cancelled mid-stream; workflow cancelled (`cancel_run()`, or the event loop closed before it finished) | `partial` | `cancelled` |
| Workflow raised | `failure` | — |

Recorded differently from what you might expect: for **chat** streams, LlamaIndex's own
background writer (a thread for `stream_chat`, a task for `astream_chat`) drains the
model stream into chat history whether or not you read `response_gen`, so the capsule
closes when that writer finishes and records `success` (or `failure` if the stream
raised) even if you stopped reading early — the model call did run to completion.
Abandoning `stream_events()` does not end a workflow either: the capsule follows the
run, not the event stream. A call made while a stream is being produced (a
sub-question engine queried from inside the token generator, say) records into the
open capsule.

Optional: `run_name=` (defaults to the class name), `data_dir=`.

Top-level alias: `from novafabric.adapters import wrap_llamaindex`

### Pydantic AI adapter

```python
# Install the framework: pip install pydantic-ai
from novafabric.adapters.pydantic_ai import wrap_agent

agent = wrap_agent(agent, run_name="support-bot")
result = agent.run_sync("Where is my order?")
```

`Agent.run` (async, the primary API), `Agent.run_sync`, and the streaming entry points
`Agent.run_stream` and `Agent.iter` are patched. Wrapping only `run_sync` would silently
capture nothing for async callers; wrapping only `run` would **double-count**, because
`run_sync` drives `run` internally. A re-entrancy guard is what keeps one `run_sync` call
producing one capsule rather than two — without it the inner capsule also steals the wire
hooks from the outer. The same guard makes `run` and `run_stream` (which drive `iter`)
and `run_stream_sync` (which drives `run_stream`) one capsule each, owned by the
outermost call.

**Streaming (experimental).** `run_stream` and `iter` are `async with` context managers:
the model calls happen inside your block. The capsule opens when the block is entered
and closes when it exits:

```python
async with agent.run_stream("Where is my order?") as response:
    async for text in response.stream_text():
        print(text)
```

| What happened | `status` | `metadata.partial_reason` |
|---|---|---|
| `run_stream` output read to the end (`get_output`, `stream_text`, `stream_output`, …); `iter` reached its `End` node | `success` | — |
| The run or your block raised (the exception still propagates) | `failure` | — |
| You left the block before the output was fully read, or broke out of `iter` before `End` | `partial` | `abandoned` |
| The run was cancelled (e.g. a `run_stream_events` consumer that stopped early) | `partial` | `cancelled` |

A call made inside the block (another `agent.run`, say) records into the open capsule.
Not patched directly: `run_stream_sync` and `run_stream_events` — they are captured
through the `run_stream` and `run` they drive, so their capsules carry
`entry_point: run_stream` / `run`.

Top-level alias: `from novafabric.adapters import wrap_pydantic_ai`

### Haystack adapter

```python
# Install the framework: pip install haystack-ai
from novafabric.adapters.haystack import wrap_pipeline

pipe = wrap_pipeline(pipe, run_name="rag-qa")
result = pipe.run({"retriever": {"query": "..."}})
```

Patches `run` in place and returns the same object. `AsyncPipeline.run_async` is patched
too when present, because Haystack exposes the async variant as a separate method rather
than as a coroutine returned by `run`. Haystack 2.x's `AsyncPipeline.run` drives
`run_async` internally, so the same re-entrancy guard as the Pydantic AI adapter keeps
one call producing one capsule. `AsyncPipeline.run_async_generator` is captured too (works
today): its capsule closes when the generator ends, and a generator you stop reading early
is recorded `partial`.

Top-level alias: `from novafabric.adapters import wrap_haystack`

### Hugging Face smolagents adapter

**Status: experimental** (since v0.109.0).

```python
# Install the framework: pip install smolagents
from novafabric.adapters.smolagents import wrap_agent

agent = wrap_agent(agent, run_name="support-bot")
answer = agent.run("Is SKU-1042 in stock?")
```

Patches `run` in place and returns the same object; `run` keeps its arguments, return value
(including `RunResult`), exceptions and the laziness of `stream=True`. Each user-visible `run()` writes one
Run Capsule with a `trace.jsonl` span per agent step and one `tool-calls.jsonl` record per tool call named
in a step. Tool calls are recorded **at step granularity** (the framework reports one outcome per step, not a
result per call), are observed and never served by replay, and a `CodeAgent` step is one
`python_interpreter` call — the tools its generated code calls are not individually visible. Managed
agents record as spans inside the parent's capsule. Another wrapped agent run from inside a captured run in
the same thread (a tool that calls `other_agent.run(...)`) records its steps and tool calls into the open
capsule, its spans marked `nested_run: true`; a nested `stream=True` run records only its model calls. `interrupt()` is a *cancelled* partial run; a run
that stops at `max_steps` carries the tag `agent_state=max_steps_error`. Model calls are recorded by the
wire hooks, not by this adapter. What is and is not recorded, the inference capture, and the opt-in Hub
and evaluation receipts: [Hugging Face](integrations/huggingface.md).

Top-level alias: `from novafabric.adapters import wrap_smolagents`

> The LlamaIndex, Pydantic AI, Haystack and smolagents frameworks are optional and are **not** NovaFabric extras — install the
> framework package itself. Each module stays importable without its framework; the
> `wrap_*` call raises `ImportError` naming the install command.

### nova energy probe

Report which energy counters this host can actually read (the ground truth the forgery
guard checks against). On hardware that cannot attribute per-action energy, receipts are
honestly marked `unavailable` rather than fabricated.

```bash
nova energy probe
```

Options: `--rapl-base PATH` — read RAPL counters from this sysfs base instead of
`/sys/class/powercap` (for testing, or hosts without Linux RAPL).

### nova energy attest

Write one `EnergyReceipt` per action into `energy-receipts.jsonl` for a captured capsule.
The degrade-safe default emits honest `unavailable` receipts; Slurm `sacct ConsumedEnergyRaw`
yields the measured per-job class. A `ConsumedEnergyRaw` that is not a finite, non-negative
number below Slurm's `NO_VAL64` sentinel is not a reading and yields no measured receipt. If `energy-receipts.jsonl` in the capsule is a symlink
(or a FIFO), the command refuses with exit 2 and never writes through it.

Running it again replaces the per-action receipts. Job-level receipts already in the file,
such as the SLURM runner's `sacct` total, are kept; the printed count covers the per-action
receipts only. If the existing file cannot be read, the command exits 2 and leaves it unchanged.
A counter value in `energy-samples.jsonl` that is not a number also exits 2, and nothing is
written.

A sealed capsule takes no new file, and a sealed receipts file is never written again: without
`--output` the command exits 2 and writes nothing (works today). `--output` writes the receipts,
with the job-level ones already in the capsule, to a file outside it. `nova energy verify` and
`nova energy report` read only the file inside the capsule, so they do not check that copy.

When `energy-samples.jsonl` gives a node total, each action gets an `apportioned` share of it by
wall-clock time (`duration_ms`, `duration_s`, or `started_at`/`finished_at`). An action with no
recorded timing gets an even `1/n` share, never 0 J, and `attribution_basis` says so; the timed
actions share the rest (works today).

```bash
nova energy attest ./my-capsule
nova energy attest ./my-sealed-capsule --output receipts.jsonl
```

Options: `--node-id TEXT` — node id recorded in each receipt (default: the host name); `--rapl-base PATH` —
as for `nova energy probe`; `--output, -o PATH` — where to write the receipts (default:
`<capsule_dir>/energy-receipts.jsonl`).

### nova energy verify

Re-check receipt integrity (payload-hash) and honesty/forgery consistency, then report the
energy conservation status. Forgery-guard exit codes: `3` integrity failure, `0` OK.

Each receipt must name a counter it could have read. Each of these is a consistency error,
exit `3`:

- a `measured` or `apportioned` receipt on a node with no counter in `counters_available`;
- a `measured` or `apportioned` receipt whose physical source (`nvml`, `rapl_pkg`,
  `rapl_dram`, `ipmi_bmc`, `sacct_energy`, `cgroup_v2`) is not among the node's
  `counters_available`;
- a `declared` receipt whose source is not a declared one (`declared_model_table`,
  `declared_tdp`), for example an estimate filed under `rapl_pkg`;
- a declared source with a confidence other than `declared`.

Comparing attributed energy with a node total needs that total, and the command supplies none
today, so the status is always `unmeasurable`. Exit `4` (conservation diverged) is reserved
and is not produced.

```bash
nova energy verify ./my-capsule
```

### nova energy report

Tabulate the receipts in a capsule (`--format table|json`), showing source, confidence,
and joules per action.

```bash
nova energy report ./my-capsule --format table
```

**Reference:** `src/novafabric/energy/`, ADR-0093 ([index](./decisions.md)).

### nova ledger anchor

Build per-stream sidecar hash-chains over a capsule's jsonl event streams and write a
DSSE-signed checkpoint. Requires a signing key. The `.jsonl` files are never mutated, except
that [`--rotate-from`](#ledger-key-rotation) appends one line to `attestations.jsonl`.

```bash
nova ledger anchor ./my-capsule --key ~/.config/novafabric/keyring/ed25519.pem
```

Options:
- `--key PATH` (required) — PEM Ed25519 private key that DSSE-signs the checkpoint
- `--node-id TEXT` — signing node identity recorded in the checkpoint (default: `local`)
- `--epoch INT` — ratchet epoch of the signing key (default: `0`); `nova ledger verify --observed-epoch` rejects a checkpoint below the epoch you last saw
- `--agent-id TEXT` / `--principal TEXT` — optional agent identity and principal (OIDC/RBAC subject) bound into the checkpoint
- `--root-pubkey PEM` — **experimental**. A public key you hold outside the capsule, against which the `attestations.jsonl` lines are checked. A key-rotation line signed by the current key hands over to the incoming key, a later line from the retired key is refused, and `--key` must be the current key. Without the option the `--key` is the root, and a retired key is not refused (a warning on stderr says so when the capsule rotates away from `--key`). A file that cannot be read or holds no Ed25519 public key exits `1`.
- `--rotate-from PEM` — **experimental**. The private key that is current now: rotate this capsule to `--key`. Needs `--root-pubkey`. See [Ledger key rotation](#ledger-key-rotation).

**What it refuses (works today).** A sealed capsule whose seal does not cover every file exits
`1` with `files-not-covered` (a seal that fails verification exits `2`), by the rule of signed
evidence attestations (see `nova evidence`). The checkpoint also never chains an
`attestations.jsonl` line that the `--key` given here did not sign for this capsule: an added,
edited or copied line, a line another key signed (with `--root-pubkey`: a key the root does not
vouch for), or one written before lines were signed exits
`1`, and nothing is written. A capsule anchored with `attest-replay --anchor` before lines were
signed therefore cannot be anchored again; its existing checkpoint still verifies. Other `.jsonl`
streams have no per-line signature.

An anchor never writes through a link. If `.ledger/`, or a file the anchor would write in it,
is a symbolic link or not the expected kind of file, `nova ledger anchor` and
`attest-replay --anchor` name it, exit `2` and write nothing.

An anchor never breaks a seal: when the seal covers a file it would rewrite (a capsule sealed
after it was anchored), `nova ledger anchor` exits `1` and writes nothing, and so does
`attest-replay --anchor`, which also refuses when the seal covers `attestations.jsonl`. When the
seal covers the ledger, that capsule cannot be anchored again: no command re-seals a capsule.
When it covers only `attestations.jsonl`, `nova ledger anchor`, which appends no line, still
works. A capsule sealed by `nova capture` has no ledger in its seal and can be anchored
afterwards, more than once. The seal does not cover that ledger: `nova ledger anchor` says so in
one warning on stderr, and `nova verify --strict` then fails on the capsule (`nova verify`
without `--strict` still passes; `--strict` with [`--ledger-pubkey`](#ledger-attachment) accepts
a verified ledger). `attest-replay --anchor` is the same for `attestations.jsonl`
and `.ledger/`: one warning on stderr, and `nova verify --strict` then fails on the capsule, with
or without `--ledger-pubkey`, because nothing recognises `attestations.jsonl`.

#### Ledger key rotation

**Experimental.** A rotation is per capsule. It appends one line to `attestations.jsonl`, signed
by the old key, that names the new public key and holds the SHA-256 of every byte of the stream
before it (`prior_sha256`), then anchors with the new key:

Every rotation needs `--root-pubkey`, the first public key: a capsule without attestation lines
records no key, so nothing else could tell a wrong `--rotate-from` from the right one.

```bash
nova ledger anchor ./my-capsule --key new.pem --rotate-from old.pem --root-pubkey old.pub.pem
nova ledger anchor ./my-capsule --key newer.pem --rotate-from new.pem --root-pubkey old.pub.pem

nova ledger verify ./my-capsule --root-pubkey old.pub.pem --pubkey newer.pub.pem
```

Capsules that will not be anchored again need no rotation: they verify with `--pubkey old.pub.pem`
as before, and nothing already signed is re-signed. New capsules start with the new key.

**What a rotation does not do.**

- **`--root-pubkey` alone does not catch stripping or a rollback.** Whoever holds the old key can
  remove the rotation line and everything after it, sign again with the old key, and pass under the
  root. A copy of the capsule from before the rotation, put back as it was, passes under the root
  too, without any key. Only `--pubkey` with the new public key, which you keep outside the capsule,
  refuses either.
- **Without a seal, a rotation line is not tied to one capsule.** It names the manifest's `run_id`, so it can
  be copied into another copy of the same run and anchored there by a key it hands over to. On a
  sealed capsule the line also signs the seal id (`seal_capsule_id`), and a line signed for
  another seal is refused. Removing `.seal/` removes that check; `nova verify` then reports the
  capsule as unsealed.
- **There is no revocation.** A stolen old key still signs capsules that nobody knows were
  rotated, and capsules that never were.
- **A static PEM signing key gives no forward security.** `nova ledger` signs with the PEM file
  you name, not with the [ratchet](#nova-seal-ratchet-experimental-v0500-adr-0089) keys.
- On a capsule without a seal, the current key can still rewrite the other streams and anchor
  again. On a sealed capsule, run `nova verify` as well.

**Refusals and failures.** A rotation is refused, with exit `1` and nothing written, when
`--root-pubkey` is missing, when `--rotate-from` is not the current key, when `--key` was already used in the capsule, when a line
of the stream is not acceptable, or when the seal covers `attestations.jsonl` or the ledger, or
when `.ledger/` is not a writable directory, when a `*.jsonl` stream is not a readable file, or when a
chain file is left from a stream that is gone (`attest-replay --anchor` checks these too). A rotation
line without `prior_sha256` is refused too: earlier releases could write one through the
library. In a sealed capsule a rotation line must be signed for that seal or be covered by it (it was
written before sealing). A rotation line, and every line after it, must name the manifest's
`run_id`; lines before the first rotation may name the capsule directory instead, as earlier releases
wrote them. A capsule whose manifest has no `run_id` cannot be rotated. If a run stops after the line was written and before the checkpoint, run the
same command again; it adds no second line. If the old private key is lost, the capsule cannot be rotated and
keeps its last checkpoint. On a sealed capsule a rotation can create `attestations.jsonl`, which
`nova verify --strict` then reports, with or without `--ledger-pubkey`.

**Seal binding (experimental).** When the capsule is sealed, the checkpoint `nova ledger anchor`
writes carries the id of that seal (`extensions["io.novafabric.seal_capsule_id"]`, the SHA-256 of
the seal's signed payload) inside its signed body, and `nova ledger verify` exits `3` (tamper)
for a checkpoint that names a seal the capsule does not carry: a `.ledger/` copied from another
capsule, or left behind when the seal was removed. Seals that `nova redact` renamed away count as
carried. A checkpoint written before this, or on an unsealed capsule, has no binding and is not
judged. `nova ledger verify` does not verify the seal itself, so another capsule's `.seal/`
copied next to such a checkpoint still passes it; `nova verify` rejects that capsule.
The binding does not make `.ledger/` covered by the seal: `nova verify --strict` still
reports it unless you pass the signer's key with
[`--ledger-pubkey`](#ledger-attachment), and the checkpoint's signature still has to be checked
with that key (`--pubkey` here).

### nova ledger verify

Verify the chains against the signed checkpoint. Detects content edits, reordering, and
truncation even after a host compromise. Exit codes (ADR-0094): `0` ok, `3` tamper,
`4` reorder, `5` truncation, `6` bad signature (with `--pubkey` or `--root-pubkey`), `7` epoch
rollback (with `--observed-epoch`), `8` Merkle inclusion failure, `9` external-anchor mismatch,
`10` no checkpoint.

A damaged or half-written ledger file gives a verdict, not a traceback: a checkpoint that is
not a JSON object exits `10`; one with no usable stream list or epoch, and an unreadable
sidecar chain, exit `3` (`nova ledger status` shows that stream as `tamper`).

**Rotated keys (experimental).** `--root-pubkey PEM` names the first public key, held outside the
capsule. The `attestations.jsonl` lines are then checked (a refused line exits `3`), and the
checkpoint must be signed by the key the [rotations](#ledger-key-rotation) lead to (exit `6`). If
`attestations.jsonl` has lines and the checkpoint signs no head for that stream, verification exits
`3`: nothing the current key signed vouches for them.
`--pubkey` given with it must be that current key (exit `6`). **The root alone does not catch a
rotation that the old key removed, together with everything after it, or a copy of the capsule
put back from before a rotation**; only the `--pubkey` pin does. There is no revocation. A root or pin that cannot be read or is not an Ed25519 public key
exits `1`.

**Without `--pubkey` or `--root-pubkey` the signature is not checked.** The chains, epoch and anchor are checked
against the checkpoint, but a ledger edited and then re-anchored with any key passes that, so
exit `0` prints `✓ ledger structure consistent — signature NOT VERIFIED`; only a verify with
`--pubkey` or `--root-pubkey` prints `✓ ledger OK`. Releases up to v0.107.0 printed `✓ ledger OK` either way.

Exit `8` applies to a checkpoint that carries a `merkle` block (one appended to a NovaSeal
Merkle log through the Python API, `sign_checkpoint(..., merkle_log=...)`): its `leaf_hash`
must be the hash of this checkpoint's signed body, its root is verified only together with
its `tree_size` (ADR-0313; checkpoints logged before v0.106.0 lack it and exit `8`), and its
inclusion proof must recompute that root. `nova ledger anchor` does not append to a log, so
its checkpoints carry no `merkle` block, make no inclusion claim and are not checked for
one.

**What exit 0 proves about inclusion.** Without `--merkle-db`, only that the `merkle` block
is *self-consistent*. The block is written after signing and is not covered by the
checkpoint signature, so a fabricated tree that no log ever held — a one-leaf tree whose
root is the checkpoint's own leaf passes — or a removed block also exits 0; the output says
`merkle block self-consistent only`. With `--merkle-db PATH` (**experimental**; the
NovaSeal Merkle log the checkpoint was appended to, SQLite path or Postgres DSN, never
created) the log must hold this checkpoint's leaf at `log_index` and reproduce the recorded
`(tree_size, root)` from its own leaves; a checkpoint without a `merkle` block must be in
the log. Either failure exits `8`; a `--merkle-db` that does not exist exits `2`. This proves
inclusion in the log you supplied, not that others see the same log (witnessing, ADR-0097).

```bash
nova ledger verify ./my-capsule --pubkey k.pub
nova ledger verify ./my-capsule --root-pubkey first.pub --pubkey current.pub
nova ledger verify ./my-capsule --pubkey k.pub --merkle-db ~/.novafabric/novaseal-merkle.db
```

### nova ledger status

Show the current chain heads and checkpoint state for a capsule.

```bash
nova ledger status ./my-capsule
nova ledger status ./my-capsule --format json
```

Options: `--format table|json` (default: `table`).

**Reference:** `src/novafabric/trust/ledger/`, ADR-0094 ([index](./decisions.md)).

### nova safety-case build

Compile a Claims-Arguments-Evidence safety case from a capsule's real artifacts (evals,
seals, criterion bindings, replay attestations) against a template. Naked (unsupported)
claims are a schema error. Each backing state is decided from the artifact's **content**:

| Evidence | SUPPORTED when | otherwise |
|---|---|---|
| Eval (`eval-results/*.json`) | the whole Wilson interval is at or above the pass threshold (0.7) and κ, when reported, is ≥ 0.6 | κ < 0.6, a κ that is not a finite number, or an interval straddling the threshold → CONTESTED; an interval wholly below it, or a failing consensus verdict (`fail`, `rejected`, `unsafe`, …) → UNSUPPORTED; no interval → UNKNOWN (a stored interval counts only when both ends are finite and 0 ≤ lo ≤ hi ≤ 1). Every file counts and the weakest decides; a file that is not a JSON object makes the others at most CONTESTED |
| Completeness (`completeness.json`) | it parses and reports no dropped events | dropped events → CONTESTED (the counts are in the reason); not a completeness assertion → UNKNOWN |
| Seal | the capsule's `.seal/` verifies (signature, content binding, capsule id) | a `.seal/` that does not verify → CONTESTED; a file named `seal-bundle.json` or `seal.json` is not a seal |
| Replay (`attestations/reperformance.json`) | the DSSE signature verifies under a `--replay-pubkey` key, the subject is this capsule's current `capsule.yaml`, and what the claim asks for is shown. A claim of **measured equivalence** (for example Annex IV item 13) needs `match` of `semantic-match` with a recorded `mocked` fidelity comparison: every required check present and agreeing, bound to the original and the replay capsule (run ids, `capsule.yaml` SHA-256, scope) (inductive). A claim of **eligibility** only (clymer `C-record-integrity`, `replay_scope: eligibility` in the template) is also met by an attestation whose `replay_mode` is `exact` (`match` `exact` or `not-compared`), which records that the run met the exact-replay preconditions and re-executed nothing (deductive); an `exact` record from another mode, or one naming no mode, is unknown | unsigned or no trusted key, a `match` of `exact` or `not-compared` for an equivalence claim, or a `semantic-match` without a complete bound comparison (including records signed earlier) → UNKNOWN; another capsule state, an empty-input capsule digest, `mismatch`, a `diverged` comparison, a check that differs, or a binding to another run or capsule → CONTESTED |

Releases up to v0.107.0 decided these from the files' existence: an eval whose interval lay
wholly below the threshold, a completeness assertion reporting dropped events, any parseable
`seal.json`, and an unsigned hand-written replay file were all SUPPORTED.

When the capsule has a seal that does not verify (with your `novaseal.yaml` profile, so a
pinned signer CA applies), no claim is SUPPORTED: every claim that would be is CONTESTED with
the reason "The capsule's seal does not verify."

```bash
nova safety-case build ./my-capsule --template clymer-generic-v0 --output case.json
nova safety-case build ./my-capsule --replay-pubkey ed25519.pub.pem --output case.json
```

- `--replay-pubkey PATH` — PEM ed25519 public key a re-performance attestation must be signed
  by to count (repeatable; the key `nova evidence attest-replay --key` signed with).

### nova safety-case verify

Re-verify a safety case against the capsule it was built from:

- **artifacts** — every in-bundle artifact the case cites is re-hashed. The paths come from
  the case file, so each is read without following links and must lie inside the capsule;
  an absolute path, `..` or a link is refused (exit `4`).
- **`case_hash`** — recomputed over the body (exit `3`). It is an unkeyed digest anyone can
  recompute, so it detects an edit, not a forgery.
- **I1** — no naked claims (an argument strategy alone is not support), no claim stated
  stronger than its weakest child claim, and every `evidence_ids`/`children` entry and
  `top_claim_id` resolves to a node of the right type (exit `5`). The claims argued under a
  strategy are read from the case's template: each must be in the case when the claim lists
  its strategy, and an unknown `template_id` fails.
- **subject** — `subject.capsule_hash` must be the SHA-256 of the capsule's `capsule.yaml` now,
  and a capsule directory named by a run ULID must be among `subject.run_ids` (exit `6`).
- **replay claims** — a claim stored SUPPORTED on a replay attestation is re-judged from the
  attestation file with the rule the compiler uses (a measured, bound comparison for an
  equivalence claim; an exact-mode attestation also meets an eligibility claim). No key is
  needed, and the attestation's signature is **not** checked here: it is checked when the case
  is compiled (`--replay-pubkey`), and the file's digest is re-checked above. A case compiled
  before that rule can hold one the file does not back; it is
  reported as **stale**, not tampered: the case is intact and should be rebuilt (exit `7`).

Releases up to v0.107.0 checked none of the subject, accepted dangling references, and hashed
any path the case named, so a case built for one capsule verified against another.

Exit `7` is not a verification failure of the case's integrity: the hash, artifacts, references
and subject all verify, and the finding names the claim and why its attestation no longer backs
it. Rebuild with `nova safety-case build`.

Exit `1` means the capsule or the case file could not be used: missing, not a regular file (a
directory or FIFO is refused before it is opened), unreadable, not UTF-8, not JSON, or not a
safety case. `nova safety-case export` reads the case file the same way.

```bash
nova safety-case verify case.json --capsule ./my-capsule
```

### nova safety-case export

Render a safety case as JSON, Markdown, or a regulatory safety-case document
(`--format json|markdown|annex-iv|nist-rmf`). The `annex-iv` renderer (experimental,
ADR-0095) binds to the same 15 EU AI Act Annex IV element ids as
`compliance/export/annex_iv_mapping.yaml`; `nist-rmf` renders the NIST AI RMF view.
Honesty is structural: a CONTESTED claim renders its reason, an UNSUPPORTED claim is never
laundered to "compliant", and a not-quantified residual risk is never fabricated. A case
compiled before replay claims were checked against a comparison (its `created_by` carries no
`replay_rules`) is read as not re-checked: every format, `json` included, shows a claim it holds
as SUPPORTED on a replay attestation, and the claims that rest on it, as UNKNOWN with a "stale"
note, and a notice goes to stderr. The `json` export names them in `stale_replay_claims`, carries
`"presentation": "stale-replay-claims-withdrawn"` and a `case_hash` over what it shows (it
verifies as a case of its own). `--stored` (json only) gives the record as compiled, marked
`"presentation": "stored-not-a-statement-of-support"`. A withdrawn export keeps the original
`case_id` but has a different `case_hash`, so index exported cases by `case_hash`, not by
`case_id`. An export cannot see the capsule, so an earlier case whose replay claim is still backed (an exact-mode eligibility claim)
also shows as stale until it is rebuilt: run `nova safety-case verify` with the capsule to see
which claims are affected, then `nova safety-case build` again. An export does not check
`case_hash` or the stamp; `verify` is the check. A signed case envelope made earlier cannot be
re-judged: recompile and re-sign.

```bash
nova safety-case export case.json --format markdown
nova safety-case export case.json --format annex-iv --output annex-iv.md
nova safety-case export case.json --format nist-rmf --output nist-rmf.md
nova safety-case export case.json --format json --stored --output stored.json
```

### nova evidence bind-custody

Build the FRE-902(14) court-admissibility block (chain-of-custody + self-authentication) for a
capsule, from the hash-chained audit log + capsule Merkle root. Invariant I3: unwitnessed fields
are `null` + `operator_declared`, never fabricated. With `--key`, the capsule hash is signed and
the signature itself is carried in the block (`self_authentication.certification.signature`) so a
checker can re-verify it. Without `--key`, a `--provenance oidc` or `novaseal-identity` custodian
has nothing vouching for it and is recorded as `operator_declared` (releases up to v0.107.0 took it
on the operator's word). `hash_at_acquisition` is the capsule's Merkle root when the block is
bound. `hash_verified_against_acquisition` is `true` only when the capsule's capture-time NovaSeal
seal verifies against its content, because the seal is what shows the content as acquired. An
unsealed or edited capsule therefore binds as `requires-foundation`. Before this release the field
was always `true`, and the block said NovaSeal had signed the record whether or not it had.

```bash
nova evidence bind-custody 01HX... --custodian alice@corp --provenance oidc --key ed25519.pem -o custody.json
```

Further options: `--role TEXT` — the custodian's role; `--timestamp-ok / --no-timestamp-ok`
(default off) — assert that an RFC 3161 timestamp for this capsule verifies against a TSA trust
anchor (FRE-902(14) point 4; check first with `nova verify --tsa-ca-bundle`, which must report
`timestamp_trust=anchored` — an unanchored token is not trusted time); `--output, -o PATH` —
output file (default: stdout).

### nova evidence check-admissibility

Re-witness the five-point FRE-902(14) gate for a custody block and exit `3` unless the result is
`self-authenticating`. Nothing is read from the block's own verdicts:

| Point | Witnessed by |
|---|---|
| custodian | named, not `operator_declared`, and vouched for by the trusted key below |
| signature | the carried signature verifies under `--pubkey` (the key the block names is never trusted) |
| hash | `--capsule`'s Merkle root equals `hash_at_acquisition`, **and** its capture-time NovaSeal seal verifies (the root alone shows only that nothing changed since binding) |
| timestamp | the checker's own `--timestamp-ok` (verify the RFC 3161 token with `nova verify --tsa-ca-bundle`) |
| custody | the local hash-chained audit log holds exactly the block's custody events for that run, and its chain verifies |

A point the checker was not given the material for fails, so a block alone is never
self-authenticating; each failing point is printed with its reason. Releases up to v0.107.0 re-ran
the gate over the block's own booleans, so a hand-written JSON with them set to `true` passed.

```bash
nova evidence check-admissibility custody.json --capsule 01HX... --pubkey signer.pub.pem --timestamp-ok
```

**Reference:** `src/novafabric/safetycase/`, ADR-0095 ([index](./decisions.md)).

### nova safety control show

**experimental** (ADR-0167 P2, NF-352). Read-only: list the **external** AI-control-protocol
decisions (trusted/untrusted monitoring, Ctrl-Z resample, defer-to-trusted/human, interrogate)
recorded in a capsule's `facets.frontier_safety` block. Each row shows the protocol, the decision it
produced (`accept | edit | resample | defer | audit`), the governed action's digest, the monitor
identity digest (never its prompt), the protocol's own `verdict_ref`, and — for a monitor that also
acted as a C4 guardrail — the `guardrail_decision_ref` digest. `--action <sha256:…>` filters to one
governed action; `--json` emits machine-readable output.

Every output prints the in-mission-boundary line: NovaFabric **records** the decision; it never
runs the protocol, computes a verdict, or blocks the workload. `nova safety` is a different
command from `nova safety-case` (ADR-0095).

```bash
nova safety control show --capsule 01KZ...
nova safety control show --capsule ./my-capsule --action sha256:aa11... --json
```

Exit codes: `0` whenever the capsule was read (including "no decisions recorded"); `2` for a
missing/unreadable capsule or a malformed facet.

### nova safety tripwire list

**experimental** (ADR-0167 P2, NF-357). Read-only: list the **published** framework indicators
(RSP/ASL, Preparedness, FSF) that fired on a run, each bound by `commitment_ref` to the NF-353
commitment it implicates, with the digest of the observing event/eval. `--framework
anthropic_rsp|openai_preparedness|deepmind_fsf|other` filters (exact, case-sensitive; any other
value exits `2` — before this release a misspelt framework silently filtered every trigger away and
exited `0`, which read as "nothing fired"); `--json` emits machine-readable output. There is no `--fired` filter: a trigger object only exists when an indicator fired
(`fired: false` is unrepresentable by design), so the filter would be a no-op.

A fired tripwire is **reported, never acted on**: no safeguard is applied and the command still
exits `0` (`2` only on input errors). Recording is fail-open — invalid safety material is dropped
with a warning, never raised into the workload.

```bash
nova safety tripwire list --capsule 01KZ...
nova safety tripwire list --capsule ./my-capsule --framework deepmind_fsf --json
```

### nova safety signal list

**experimental** (ADR-0167 P3, NF-354/355/356/358). Read-only: list the **external**
alignment-risk evidence recorded in a capsule's `facets.frontier_safety` block — deception /
scheming / eval-awareness signals (NF-354, `verdict_source: scheming_eval`), sandbagging /
under-elicitation records (NF-355: elicitation regime, declared-ceiling digest, the evaluator's
`observed_vs_declared`), sandbox-escape / self-exfiltration / autonomous-replication attempts
(NF-356: attempt type, reported outcome, `attempt_count` and report digest — **never** the exploit
payload), and elicitation-during-deployment records (NF-358: reported effort, with
`no_ceiling_computed: true`). `--type deception|sandbagging|autonomy|elicitation` filters to one
kind; `--json` emits machine-readable output (with `total_attempt_count` when autonomy attempts are
included — a sum of reported counts, not a risk score).

Every signal, comparison and outcome shown is an external evaluator's, held by reference.
NovaFabric runs no scheming detector, no sandbox-escape test and no elicitation, and computes no
capability ceiling. A reported *successful* escape is **reported, never acted on**: the command
exits `0` whenever the capsule was read, and `2` only on input errors (missing/unreadable capsule,
malformed facet, unknown `--type`). This one reader replaces the spec's separate `signal show`,
`sandbagging show` and `autonomy list` verbs.

```bash
nova safety signal list --capsule 01KZ...
nova safety signal list --capsule ./my-capsule --type autonomy --json
```

The rest of the ADR-0167 `nova safety …` surface (`threshold`, `commitment`, `gate`, `case`,
`verify`) is **planned** (P1 ships as a library facet only; P4–P5 are future design).

**Reference:** `src/novafabric/frontier_safety/`, `src/novafabric/cli/frontier_safety.py`,
ADR-0167 ([index](./decisions.md)).

### GET /api/runs/{id}/energy (dashboard API)

Return the energy receipts and conservation status for a run (experimental, ADRs 0093/0094/0095).
Token-gated, read-only. Requires `nova serve` to be running.

```
GET /api/runs/{id}/energy
Authorization: Bearer <token>
```

Response includes the per-action `receipts` (source, confidence grade, joules) plus an
unsigned energy `conservation` block. Its `status` field can be `balanced`, `diverged` or
`unmeasurable`; the endpoint supplies no node total today, so it is always `unmeasurable`
(`conservation` is `null` when the run has no receipts). The React EnergyTab
panel that renders this is the remaining frontend follow-up (**not yet built**).

### GET /api/runs/{id}/ledger (dashboard API)

Return the Adversary-Anchored Ledger verify status for a run (experimental, ADR-0094).
Token-gated, read-only.

```
GET /api/runs/{id}/ledger
Authorization: Bearer <token>
```

Response includes the per-stream chain verify result and the tamper-taxonomy exit code
(content edit / reorder / truncation / bad signature / no checkpoint).

### GET /api/runs/{id}/safety-case (dashboard API)

Return the compiled Claims-Arguments-Evidence safety-case tree for a run (experimental,
ADR-0095). Token-gated, read-only. The optional `template` query parameter selects the CAE
skeleton.

```
GET /api/runs/{id}/safety-case?template=clymer-generic-v0
Authorization: Bearer <token>
```

Response is the compiled CAE tree with backing states (SUPPORTED / UNSUPPORTED / CONTESTED /
UNKNOWN). The dashboard's **Spine** tab renders this tree with each claim's backing state
(`ui/dashboard/src/components/dashboard/tabs/SpineTab.tsx`).

---

## Summary and next steps

The `nova` CLI is a complete, self-hosted toolkit: capture a run, replay it,
diff two runs, trace lineage, and export signed evidence — all locally, offline,
with no accounts. A typical first pass through the five primitives looks like:

```bash
# 1. Capture — turn any command into a Run Capsule
nova capture python agent.py

# 2. Validate — confirm the capsule is schema-valid
nova validate ~/.novafabric/capsules/<ulid>/

# 3. Replay — re-run against the recorded LLM/tool calls (default: mocked)
nova replay ~/.novafabric/capsules/<ulid>/

# 4. Diff — structurally compare two runs; fail CI on any regression
nova diff ~/.novafabric/capsules/<ulid-a>/ ~/.novafabric/capsules/<ulid-b>/ --assert-no-regressions

# 5. Trace — see what a run consumed and what it would impact
nova lineage provenance <ulid>
nova lineage blast-radius <ulid>

# 6. Prove — build a signed Evidence Bundle an auditor can verify offline
nova export-evidence ~/.novafabric/capsules/<ulid>/ --key ~/.novafabric/keys/signing_key.pem \
  --output evidence.zip
```

`sha256sum` and an ed25519 verifier check the resulting `evidence.zip`'s file digests and
signatures with no NovaFabric runtime; `nova verify evidence.zip` runs the full check. The vendored schemas make it a time
capsule: it still verifies years later against the same schemas it was built
with.

### Where to go from here

- **Concepts and the five-primitive model** — see the project README and
  [`docs/`](.) guides.
- **Writing a capture hook plugin** — [`docs/integrations/writing-a-hook-plugin.md`](integrations/writing-a-hook-plugin.md).
- **NovaSeal configuration** (signature + RFC 3161 timestamp + Merkle log) —
  [`docs/novaseal-configuration.md`](novaseal-configuration.md).
- **Server deployment** (Postgres, OIDC, RBAC) —
  [`docs/ops/server-deployment.md`](ops/server-deployment.md).
- **Dashboard capabilities and CLI-parity matrix** — [`docs/dashboard.md`](dashboard.md).

### A note on what is planned versus shipped

Several sections above (the NovaSeal signing **service**, the cluster-scale
collector binaries, parent/child capsules, the production RLS MetadataStore, the
object capsule store, lineage-at-scale, and the live topology dashboard) describe
**planned or experimental** cluster-scale direction. They are documented here for
completeness, but the local-first core — capture, validate, replay, diff,
lineage, signed Evidence Bundles, the SQLite registry, and OPA/Rego promotion
gates — is what works today and never depends on any of them.

When in doubt, run `nova <command> --help`: the terminal is always the
authoritative description of the installed version.
