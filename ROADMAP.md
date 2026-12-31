# NovaFabric Roadmap

> **Label glossary:** `experimental` — ships and works, interface may change before v1.0 schema freeze; `prototype` — implemented but not validated at target scale or runtime; `planned` — not yet implemented; `research` — lives only in the maintainers' internal design record. No item is listed as shipped until tests pass and the feature ships in a release.
>
> **Compliance note:** NovaFabric produces evidence that *supports* compliance workflows. It does not guarantee compliance with any regulation or standard.

---

## Now / Next / Later — the 10-second version

The rest of this file is a reference, not an orientation. This is where the project actually is,
and where an outside contributor fits.

### Now — being worked

| | Where |
|---|---|
| **Freeze the v1.0 capsule format** — blocked on **0 of 3** independent [design-partner](docs/governance/design-partners.md) sign-offs. No amount of engineering unblocks it. | The single largest gate on v1.0 |

*(RFC-0001 — `runs` partition key vs. tenant idempotency — previously listed here as
the cause of a red `unit` job, was **accepted 2026-08-06** and implemented in
migration `v004` / ADR-0226; issue #23 is closed and its tests pass. This row had
been stale for a month — re-derived 2026-09-04.)*

### Landed — v0.102.0, first batch (2026-09-24)

Ten accepted-but-unbuilt ADR slices, all **experimental**, none changing `schemas/run-capsule.*`
(detail: CHANGELOG `[0.102.0]` → Added; rows in the internal implementation-status record):

| ADR | Slice | Surface | Still open |
|---|---|---|---|
| 0055 | x509 CA-bundle chain validation (trust step 2) | `nova verify --ca-bundle`, `novaseal.yaml ca_bundle:` | CRL/OCSP revocation, mixed-mode `verify.trust_bundles`, sigstore profile |
| 0122 / 0123 | Session index (P3), portable session bundle (P4), replay sub-range + per-turn modes + dry-run (P5) | `nova session reindex\|export\|verify-bundle\|import`, `session replay --from/--to/--turn-mode/--dry-run` | signed session bundle; 0123 P2 state seam, P4 composed attestation |
| 0126 | `deployment_environment` in the policy input (P3); `nova diff --environment` + `--group-by environment` (P2, v0.103.0); replay-gate wiring (v0.103.0) | `input.resource.deployment_environment` (export + `replay_mutating` gates), `nova diff --environment\|--group-by environment`, `nova replay --environment` | a built-in (default-bundle) environment-conditioned gate. `nova list` lists registry *assets*, which have no deployment environment — capsule listing by environment is `nova query --where 'deployment_environment = …'` (works today) |
| 0127 | OTel `SeverityNumber` on emitted spans (P4 emit half) | `nova capture --emit-otel-genai` | inbound consumption landed (P4 inbound row, second batch); standalone `resourceLogs` ingest remains — needs a decision on where span-less log records land (a sealed capsule is never amended) |
| 0159 | NF-276 validation independence, NF-277 retention posture | `nova export-model-independence`, `nova export-retention` | NF-272/273/274/278/280 |
| 0162 | NF-303 ODD record, NF-310 trajectory chain (P2) | `nova embodied odd show`, `nova embodied trajectory verify` | P3–P5 |
| 0164 | NF-323 reproducibility receipt, NF-324 FAIR Workflow-Run-RO-Crate (P2) | `nova science receipt build\|verify`, `nova export-rocrate-science` | Provenance Run Crate; P3–P5 |
| 0165 | NF-332 format-migration chain (P2) | `nova migrate-format` | P3 crypto re-seal (NF-333), LTV renewal (NF-334) |
| 0167 | NF-352 control decisions, NF-357 tripwire triggers (P2) | `nova safety control show`, `nova safety tripwire list` | P3–P5 |
| 0188 | Deprecation removal gate | `tests/test_deprecation_removal_gate.py`, "Removed in" register column | `/v0`→`/v1` N−2 window |
| 0208 | Usage reconcile + chargeback export (P2) | `nova server usage reconcile\|export` | per-org budgets, API-key binding enforcement (the HTTP export endpoint landed as P3, `GET /v0/usage/export` — second batch below) |

### Landed — v0.102.0, third batch (2026-09-25)

| ADR | Slice | Surface | Still open |
|---|---|---|---|
| 0070 §1/§5 | Offline RFC 3161 TSA trust chain | `nova verify --tsa-ca-bundle`, `tsa_ca_certs:` | online CRL fetch/cache, PSS signatures |
| 0150 P3 | Consent receipts, handoffs, acted-on-behalf; `nova consent withdraw` (v0.103.0) | `nova consent record\|withdraw\|show\|verify\|attest\|verify-attestation`, `nova hitl handoff list`, `nova hitl acted-as` | inclusion of the consent attestation in `nova export-evidence` bundles (the sidecar `nova consent attest\|verify-attestation` itself shipped in v0.103.0, experimental) |
| 0159 NF-280 | CAT-style lifecycle trail | `nova export-cat` | trade lifecycle (needs NF-273 facet) |
| 0162 P3 | Sim2real, teleop, timing | `nova embodied sim2real\|teleop\|timing` | NF-309 device identity |
| 0163 P3 | A2A payment chain, agreement, invoice | `nova settlement chain` | bind/show/verify/reconcile/finality CLIs |
| 0164 P3 | Lab experiment + instrument provenance | `nova science lab`, `nova science instrument show` | P4–P5 |
| 0168 P2 | Transitive trust path | `nova trust-path show\|verify` | writer CLIs, P5 seal |
| 0170 P2 | Liability chain, SLA breach, coverage trigger | `nova insurance liability\|sla\|coverage` | features/loss/subrogation/insurability |
| 0171 P2 | Access ledger + cross-run derivation | `nova memstore access ledger\|derive\|provenance` | cross-run index |
| 0206 P2 (SQLite; Postgres + `/v0/assets` v0.103.0) | Keyset pagination, one shared cursor format across both backends and the assets list | `query_runs`, `GET /v0/assets` | `(tenant_id, started_at DESC, run_id DESC)` index migration; serve delete convergence onto the shared helper (shipped in v0.103.0, experimental: `/v0` single+bulk and serve now share `capsule_delete`, with MetadataStore row removal, seal refusal and tombstone-ordered recovery). `MetadataStore.delete_run` + governed `delete_runs` shipped (v0.103.0, experimental, index-only) |

### Landed — v0.102.0, second batch (2026-09-25)

Ten more accepted-ADR slices, all **experimental**, none changing `schemas/run-capsule.*`:

| ADR | Slice | Surface | Still open |
|---|---|---|---|
| 0070 (+0055 OQ-55-3) | Offline CRL revocation for the x509 CA-bundle chain | `nova verify --crl-dir [--crl-strict]`, `crl_dir`/`crl_strict` config | online CDP fetch + cache, TSA-chain use (§1/§5 not built), delta CRLs, OCSP |
| 0117 P4 | Score-config aggregation pin | `nova experiment run --score-config`, compare `score_config` block, `--require-comparable` | pinning `nova query`/`nova trend` aggregates |
| 0124 P3 (diff half) | Agent-graph shape pre-check | `nova diff --graph-shape`, `--assert-same-shape` | replay annotation, P4 cache/view |
| 0127 P4 (inbound) | OTLP ingest reads severity back | `POST /api/otlp/v1/traces` | `resourceLogs` ingest |
| 0146 P2 / NF-142 | Acted-as cost rollup (report-only) | `nova cost rollup` | facet persistence (P6) |
| 0150 P2 | Decision-context receipts, overrides, rationale | `nova hitl thread\|context\|override\|rationale` | NF-183..186, 189, 190 |
| 0159 NF-278 | ECOA / Reg B specific-reasons pack | `nova export-adverse-action` | ADR registering `feature_attribution`, then a producer |
| 0165 P3 (record-only) | Crypto re-seal record + LTV renewal chain | `nova preservation reseal\|ltv` | re-seal execution, TSA, token-level verify |
| 0167 P3 | Alignment-risk signals by reference | `nova safety signal list` | P4 gate / case leaves, P5 seal |
| 0208 P3 | HTTP chargeback export | `GET /v0/usage/export` | per-org budgets, API-key binding enforcement |

### Landed — v0.105.0 (2026-10-10)

| ADR | Slice | Surface | Still open |
|---|---|---|---|
| 0300 (+ issue #12 remainder) | Mocked replay: MCP tool-result substitution (one-to-one), fail-closed divergence with named errors, served/unmatched/unconsumed counters, support matrix; API-proxy canonical tool-call shape, Anthropic finish reasons in the schema enum, counted missing-name drops | `nova replay --mode mocked` (now fail-closed — behaviour change), `nova replay --permissive`, `replay_result.yaml` counters, `docs/architecture/replay-modes.md#support-matrix` | **experimental**. ~~Async / streaming / Responses API model calls~~ — served since ADR-0304 (below); tools on non-MCP surfaces (HTTP, shell, files, framework-native) still run live; a replay-serving `nova mcp-proxy` for non-Python MCP clients (future design); ~~`replay.yaml` `tool_overrides` inside the replayed process~~ — ADR-0306 slice 2 (below); re-running the RQ1 tool-using replay experiment (needs infrastructure) |
| 0304 (issue #16 remainder) | Mocked replay serves OpenAI Chat Completions, OpenAI Responses API and Anthropic Messages sync **and async, streamed and not**; capture records those calls with their response (`nova.streaming`, `io.novafabric.api_surface`); live network connections of the replayed process reported (observed, not blocked); the support matrix generated from `replay/_support_matrix.py` and held to the dispatcher's patch tables | `nova replay --mode mocked`, `replay_contract.network_*`, `scripts/gen_replay_support_matrix.py` | **experimental**. `parse`, legacy completions, Anthropic `messages.stream()` / `beta.messages`, `with_raw_response` stay refused; recorded model errors are replayed as the SDK's own exception class since issue #16 (capsules captured before the error detail was recorded are refused); framework-native and HTTP tool substitution (needs capture-side tool records + its own ADR); an opt-in network-deny policy (future design) |
| 0305 | Wire records under an SDK call are `transport` (marked, linked to the SDK record, kept as evidence); every model-call count and iteration reads logical calls only, with a reader-side fallback for capsules captured before the marker | `extensions["io.novafabric.record_role"]`, `io.novafabric.logical_call_id`, `novafabric.capture.record_roles`, `/api/runs/{id}` `transport_model_calls` | **works today** (v0.105.0). Manifests sealed before ADR-0305 keep their doubled `model_call_count`; adapter-plus-SDK duplicates (a different shape) not addressed; model-error replay builds on the marker |
| 0306 slice 1 | Python functions declared with `record.tool` are captured as `transport: python` tool records and served by mocked replay before the body runs, one-to-one, fail-closed (`tool_result_not_servable`), `--permissive` gated by the safety ladder; per-surface tool counters; indexed tool matcher | `novafabric.capture.record.tool`, `replay_contract.tool_calls_by_surface` / `tool_calls_refused`, `docs/architecture/replay-modes.md#support-matrix` | **experimental** (v0.105.0). Payloads kept only at `forensic`/`air_gapped`; non-JSON results not servable; nested boundaries not servable in v0.105.0 (served since slice 4, v0.106.0); ~~slice 2~~ shipped (row below), slice 3 (framework seams) planned, ~~slice 4~~ landed in v0.106.0 (row below) |
| 0306 slice 2 | `replay.yaml` `tool_overrides` enforced inside the mocked replay on MCP and `record.tool` (one decision shared with `--dry-run`, pinned dry-run == replay over every override × surface × flag); a capsule's restriction holds even under `--permissive`, its permission needs the operator's ladder flag; a strict replay refuses to start when an `allow: false` cannot be enforced (`ToolOverrideUnenforceable`, exit 3); `--permissive` runs an unmatched MCP call live only with `--allow-unknown-mutation` (behaviour change) | `nova replay` (`--permissive`, `--allow-*`, `--dry-run`), `replay_contract.tool_overrides`, divergence `override_unenforceable` | **experimental** (v0.105.0). Overrides are not enforced in `--mode intervention` (no tool dispatcher); a capsule-supplied class is never used to permit; slice 3 (framework seams) planned; ~~nested coverage, echo check, redact-then-hash for MCP~~ landed in v0.106.0 as slice 4 (row below) |

### Landed — v0.129.0 (2026-12-31)

A correctness and security release with several behaviour changes: `nova diff` and mocked replay give fewer passing
results where something is unknown, the Kubernetes runner refuses options it does not know, the console and reports
say when calls were not captured, and the secret scan reads UTF-16 text without a byte-order mark. Full list:
CHANGELOG `[0.129.0]` and [docs/releases/v0.129.0.md](docs/releases/v0.129.0.md).

New in it, all **experimental**: a system identifier on a capsule and its check in `nova diff --cycles`, read-only
server commands (`nova server workspace list|show`, `nova server service-account list`,
`nova server webhook list|deliveries`), Langfuse trace import (Python API only), a drift trigger over saved MLflow
score receipts, `record.external_prompt`, further Ray Serve and Ray Train evidence, and the Kubernetes runner's
`security_profile=restricted`.

Commands that change workspaces, service accounts or webhooks (create, disable, retry, ping) are **not planned**
without their own decision.

### Landed — v0.128.0 (2026-12-30)

A correctness and security release with several behaviour changes: every export that copies capsule files checks the
redaction proof, `nova diff` and `nova seal verify` find more, deletes and legal holds lock each other, and the
retention window of an erasure runs from the newest use of a key (experimental). Full list: CHANGELOG `[0.128.0]`
and [docs/releases/v0.128.0.md](docs/releases/v0.128.0.md).

New in it, all **experimental**: tool-call approval holds, AI gateway receipts in the capsule, per-turn fidelity of
`nova session replay`, and offline evidence from Kubernetes audit logs:

Offline evidence from an exported Kubernetes API audit log: `nova evidence k8s-audit import`, `verify` and `bind`
(**experimental**; synthetic data and one test cluster, not OpenShift;
[RFC-0007](docs/rfcs/RFC-0007-k8s-audit-offline-evidence-cli.md)).

### Landed — v0.127.0 (2026-12-27)

A correctness and security release with some behaviour changes: `crypto-shred` keeps a key that a remaining capsule
still needs (experimental), wider secret masking (rule pack 0.15.7), capsule reads off the event loop that can answer
503 when busy, and more of a model reply recorded by capture. Full list: CHANGELOG `[0.127.0]` and
[docs/releases/v0.127.0.md](docs/releases/v0.127.0.md).

New in it, all **experimental**:

| Item | Still open |
|---|---|
| Console starting views: Developer, Evidence, Operations | They change the order of tabs and the first screen only |
| `trust-path verify` as a console read, with anchors sent as PEM text (`--console-read`) | The dashboard form has no **Run** for it |

### Landed — v0.126.0 (2026-12-27)

A correctness and security release with some behaviour changes: wider secret masking (rule pack 0.15.6), more
MLflow functions refuse Databricks and follow no redirect (experimental), a 1,024 character limit for new SCIM names
and role subjects (experimental), and console checks of a file you hold. Full list: CHANGELOG `[0.126.0]` and
[docs/releases/v0.126.0.md](docs/releases/v0.126.0.md).

New in it, all **experimental**:

| Item | Still open |
|---|---|
| Fourteen checks of a file you hold, from the console's Commands tab (`--console-read`) | A key in DER, PKCS#12, JWK or UTF-16 form is not detected before sending |

### Landed — v0.125.0 (2026-12-26)

A correctness and security release with some behaviour changes: a time limit for `nova redact`, PROV-N output that
follows the W3C grammar, MLflow publish and link that follow no redirect (experimental), stricter verification of
repeated JSON keys and wider secret masking. Full list: CHANGELOG `[0.125.0]` and
[docs/releases/v0.125.0.md](docs/releases/v0.125.0.md).

New in it, all **experimental**:

| Item | Still open |
|---|---|
| Console Drift view: lists recorded drift alerts and writes `nova drift` lines to copy | The server computes no drift |
| Four checks of an uploaded file against one run, run by `nova serve --experimental --console-read` | ~~The dashboard has no form for them~~ added in v0.126.0 (row above) |
| Langfuse score receipt: how the capsule's score log holds each score of an exported file | Unsigned, Python only, names no dataset or experiment version |
| MLflow completeness grade for model versions | Never includes the weight digest or evidence of execution |

### Landed — v0.124.0 (2026-12-26)

A security and correctness release with behaviour changes (experimental unless marked): sandboxed server replay,
`nova verify` failing an unfinished capture, private and recoverable killed captures, dashboard comparison of
several runs, replay that refuses unrecorded model calls, evaluations and gates that refuse empty or damaged input,
wider secret masking, holds that also stop replacing a file of a stored capsule, a crypto-shred and a restore that keep
keys still needed, a signed list of the runs an evidence hand-over leaves out, and integrations with MLflow, Airflow, Ray,
Langfuse and Temporal. It contains what was prepared as 0.123.0, which was never tagged or published. Full list:
CHANGELOG `[0.124.0]` and `[0.123.0]`, and [docs/releases/v0.124.0.md](docs/releases/v0.124.0.md).

New in it, all **experimental**:

| Item | Still open |
|---|---|
| Read commands run from the console (ADR-0415, first slice): with `nova serve --experimental --console-read` (off by default) the Commands tab shows the result of sixty-six read commands that the server runs, through typed operations that change nothing, take no path and need the `read` scope (`pii status` needs `admin`, `kg audit` needs `audit`) | **planned**, no version yet: the other read commands. Commands that write are not covered |
| `nova pii dek-rows list`, `repair` and `remove` (ADR-0417): a row of the PII key store that cannot be read is repaired or removed without SQL, with a copy of the row and an audit entry; dry run unless `--confirm` | No command puts a removed row back, and nothing deletes the copies for you |
| `nova diff --cycles`: compares two signed assessment cycles, for example two quarters before a yearly renewal, after verifying both and every Evidence Bundle they list | Signing a cycle is Python only; inventories and evaluation outcomes are the signer's declaration, not derived from the bundles |
| `nova eval evidence-gate`: report-only `PASS_CANDIDATE` / `FAIL` / `UNKNOWN` on whether an experiment comparison has the evidence to count; unsigned evidence is `UNKNOWN` by default | It blocks nothing, and the exit code does not give the verdict (exit 2: a side that cannot be loaded or compared). The candidate is judged against `p0`/`p1`, not against the baseline's pass rate |
| `nova capsule import-temporal`: an exported Temporal event history becomes a Run Capsule, offline | Restate and DBOS journals; imported tool-call records omit `arguments`, `result` and `mutates`, which the record schema requires |

### Landed — v0.122.0 (2026-12-24)

A security and correctness release with behaviour changes (experimental unless marked): broader secret redaction,
removed-seal handling in `nova assure` and the exports, stricter budget and audit evidence, opt-in derived files in
Evidence Bundles and `nova seal migrate-bundles`. Full list: CHANGELOG `[0.122.0]` and
[docs/releases/v0.122.0.md](docs/releases/v0.122.0.md).

### Landed — v0.121.0 (2026-12-23)

A security and correctness release with behaviour changes (experimental unless marked), including offline evidence
from Run:ai exports (`nova evidence runai import` / `verify`; synthetic data only, no connector and no capsule binding,
[RFC-0005](docs/rfcs/RFC-0005-runai-offline-evidence-cli.md)). Full list: CHANGELOG `[0.121.0]` and
[docs/releases/v0.121.0.md](docs/releases/v0.121.0.md).

### Landed — v0.120.0 (2026-12-22)

A correctness and security release (experimental unless marked): the redact route refuses an unknown field, sealed
capsules are left alone by more commands and variables, more `nova serve` answers say when a seal does not verify, and
the API server can keep capsules in an S3-compatible bucket (opt-in). Full list: CHANGELOG `[0.120.0]` and
[docs/releases/v0.120.0.md](docs/releases/v0.120.0.md).

### Landed — v0.119.0 (2026-12-20)

A security and correctness release with behaviour changes (experimental unless marked): the dashboard no longer
stores a pasted token; callers without a token or without `admin` get less; a capsule whose seal does not verify takes
no score; mocked replay can serve `aiohttp` model calls by opt-in. Full list: CHANGELOG `[0.119.0]` and
[docs/releases/v0.119.0.md](docs/releases/v0.119.0.md).

### Landed — v0.118.0 (2026-12-19)

A security and correctness release with behaviour changes (experimental unless marked): no export or write path adds
a file to a sealed capsule by default; scores written after sealing go to a score store; webhooks keep credentials
and receiver text out of their records; replay requests refuse modes that were never implemented. Full list:
CHANGELOG `[0.118.0]` and [docs/releases/v0.118.0.md](docs/releases/v0.118.0.md).

### Landed — v0.117.0 (2026-12-19)

Tagged but never published; shipped in 0.118.0.

A security and correctness release with behaviour changes (experimental unless marked): a mocked replay fails when the
model request changed; dashboard links work once and no longer carry the token; `nova audit` counts only sealed
evidence where sealing is configured; commands with an output option no longer write over sealed files; the
remaining export and evidence refusals answer with fixed text. Full list: CHANGELOG `[0.117.0]` and
[docs/releases/v0.117.0.md](docs/releases/v0.117.0.md).

### Landed — v0.116.0 (2026-12-19)

A security and correctness release with behaviour changes (experimental unless marked): exports, reports and signed
attestations honour seal coverage; `nova assure` verifies the seal; score writes and imports no longer change sealed
files; sealed replay capsules verify; release builds record their commit; the Helm chart is signed; publishing needs
every mandatory check. Full list: CHANGELOG `[0.116.0]` and [docs/releases/v0.116.0.md](docs/releases/v0.116.0.md).

### Landed — v0.115.0 (2026-12-19)

A security and correctness release with behaviour changes (experimental unless marked): the knowledge graph runs in a worker
process so it cannot end `nova serve`; the server replay stream re-checks its credential; the Topology button
keeps the token out of URLs; bundle verification refuses unreadable members; an Inspect import masks more
secret-shaped names; a shared `nova serve` limits the run detail. Full list: CHANGELOG `[0.115.0]` and
[docs/releases/v0.115.0.md](docs/releases/v0.115.0.md).

### Landed — v0.114.0 (2026-12-18)

Refuse what would be lost or unproven. A safety and correctness release (experimental unless marked):
`nova restore --force` of a `pg-dump` set works over a database that has tables; the spool forwarder
keeps an existing stream's limits and deletes an event only on the acknowledgement of its own publish;
air-gap bundle verification is stricter; YAML expansion is limited; live streams use single-use tickets;
a shared `nova serve` limits comparisons; `nova redact` refuses a sealed capsule; and users an older
server deleted over SCIM are blocked at server start. Several entries change behaviour. Full list:
CHANGELOG `[0.114.0]` and [docs/releases/v0.114.0.md](docs/releases/v0.114.0.md).

### Landed — v0.113.0 (2026-12-18)

Check before you trust it. A security and correctness release (experimental unless marked): an Evidence
Bundle is not built from a capsule whose seal fails verification; the HPC hub reference config and the
Compose NATS service require credentials (nats-server 2.14.10); `nova assure` fails a capsule that
differs from its seal, stops passing LLM08/LLM09, names what a PASS did not assess and gains
`--require`; a mocked replay is `faithful` only when every required comparison was made, and replay
attestations claim a match only from a recorded comparison; overlapping captures share one set of hooks
and keep each run's records with that run; `nova server` limits request bodies; OTLP ingest stores
content only at the `forensic` or `air_gapped` capture level. Several entries change behaviour. Full
list: CHANGELOG `[0.113.0]` and [docs/releases/v0.113.0.md](docs/releases/v0.113.0.md).

### Landed — v0.112.0 (2026-12-11)

Name what failed instead of showing nothing. A hardening and correctness release (experimental unless
marked): commands, API routes and dashboard tabs that meet a damaged file, a hostile value or a failed
read name it and stop instead of a traceback, a `500`, or an empty list, `0` or "not configured";
`nova backup create` writes its archive whole or not at all and `nova restore` refuses more malformed
sets before it touches the home; `nova evidence completeness` reads drop counts from
`capture-health.json`; a `replay.yaml` deny is kept or refused, never dropped. New read-only verifiers
walk a dataset-version chain (`nova eval dataset-version verify`), a suite-provenance chain
(`nova eval suite-chain verify`) and a capsule's model checkpoint ancestry (`nova model chain`), and
`nova jobs` lists, shows and cancels durable background jobs. Seal bypasses signed before v0.111.0 are
now refused, and the Helm chart publishes again (0.110.0 → 0.112.0). Full list: CHANGELOG `[0.112.0]`
and [docs/releases/v0.112.0.md](docs/releases/v0.112.0.md).

### Landed — v0.111.0 (2026-12-11)

Report what could not be read; stop calling it verified. A hardening and correctness release
(experimental unless marked): readers, exporters and verifiers across the CLI and both servers name a
file, store or seal they could not read instead of treating it as empty, complete or verified;
`nova serve` caps request bodies at 16 MiB by default, refuses `?token=` on plain HTTP routes and no
longer prints its admin token to a non-interactive stdout (works today); mocked and intervention replay
check a sealed capsule's seal before anything runs; `nova api-proxy` and the HTTP MCP proxy relay a
streamed answer as it arrives; a server can revoke an offline token itself, and OIDC tokens must carry
`sub` and `iat`; seal bypasses respect the policy's `--bypass-valid-hours` and sign their start
(works today); the MCP evidence server gains `diff_capsules`, `get_capsule_lineage`, `--call-timeout`
and MCP `2026-07-28`; the Kubernetes runner can fill a variable from a `Secret` (`secret_env`); the
Helm chart keeps its data volumes on `helm uninstall`, its Kind job pins Kubernetes 1.37 and a chart is
pushed only after that lifecycle passes; the Compose release bundle is built, deployed on a clean runner,
signed and attached to the GitHub Release, with a post-publication check that signs the release
manifest. Full list: CHANGELOG `[0.111.0]` and [docs/releases/v0.111.0.md](docs/releases/v0.111.0.md).

### Landed — v0.110.0 (2026-12-04)

Operable on one host and checkable end to end. Highlights (experimental unless marked): a Helm
production values file, digest pinning, NetworkPolicy and PodDisruptionBudget options and a values
schema, with the chart installed, upgraded and rolled back in Kind in CI; a version-pinned Compose
release bundle with a read-only preflight, and a Compose stack with no demo passwords; a single-host
Ansible role and an OpenTofu module; `nova doctor --check-server`; an air-gap bundle with a complete
wheelhouse and an offline release-directory verifier; the release image scanned on both platforms
before any production tag exists; `nova mcp serve` for the read-only MCP evidence server (works
today; `uvx novafabric mcp serve --scope DIR` works from v0.110.0, on PyPI); `nova serve` run
identifiers checked as one path segment on every run route, tokens out of URLs and logs, single-use
evidence download tickets, and no library or OS error text in responses (works today); the
MetadataStore Alembic track in its own version table, with both tracks migrated in server mode
(works today); a Run Explorer, aligned diff, Trust Center, replay workspace and alert triage in the
dashboard, with every dashboard end-to-end spec in the release gate. Full list: CHANGELOG
`[0.110.0]` and [docs/releases/v0.110.0.md](docs/releases/v0.110.0.md).

### Landed — v0.109.0 (2026-11-22)

Replay fidelity: a strict mocked replay serves a call from the capsule or stops and names it, and
`--permissive` counts every call that runs live. Highlights: refusal of model and tool calls replay
cannot serve (`ModelSurfaceNotServable`, `ToolSurfaceNotServed`) and of connections past loopback
(`unserved_network`); generic-wire recording and serving for every model-provider host in the URL
registry, Ollama and Bedrock `Converse` (experimental); LangChain / LangGraph and OpenAI Agents SDK
tools served without `wrap_tools` (experimental, ADR-0306 r3); `replayability.json` at capture, the
fidelity verdict and replay capsule, `nova replay --hermetic`, framework-adapter capsule replay and
Hugging Face capture (all experimental). Full list: CHANGELOG `[0.109.0]` and
[docs/releases/v0.109.0.md](docs/releases/v0.109.0.md). Known limits left after it: the open-items
table under *Next*.

### Landed — v0.108.0 (2026-10-25)

A second line-by-line review of the code (about 280 findings across 15 slices), fixed with a test
that fails when each fix is reverted. Highlights: verification that checks **content** instead of
a file name or a flag (seals in audits and safety cases, maker-checker bound to the reviewed
content, revoked approvers, signed rejections); state and secrets that survive a crash (owner-only
from the first byte, durable renames, crash-safe ratchet rotation); legal holds and WORM state that
fail closed; a collector that signs or refuses to start, and a durable spool; Postgres Merkle-log
appends that are serialised; a restore RLS proof that can fail; a dashboard that shows what the
server said (no fabricated proofs, no "0 violations", confirmation before erasure); compliance
exports that state only what was recorded. Full list: CHANGELOG `[0.108.0]` and
[docs/releases/v0.108.0.md](docs/releases/v0.108.0.md). Known limits left after it: the open-items
table under *Next*.

### Landed — v0.107.0 (2026-10-23)

The code-vs-docs defect batch: about 100 defects confirmed by a line-by-line review of the
documentation against the code, a docs-vs-code audit and four attack reviews, each fixed with a
test that fails when the fix is reverted. Highlights: the capsule is untrusted input once the
workload has run (whole-tree sweep, no-follow I/O, root pin); one verifier behind every capsule and
Evidence Bundle surface; every bundle member signed; every route into production gated; legal
holds that block erasure, deletion and retention at the moment of action; a fail-closed,
fork-proof audit trail for seal bypasses. Full list: CHANGELOG `[0.107.0]` and
[docs/releases/v0.107.0.md](docs/releases/v0.107.0.md). Known limits left after it: the
open-items table under *Next*.

### Landed — v0.106.0 (2026-10-22)

| ADR | Slice | Surface | Still open |
|---|---|---|---|
| 0306 slice 4 | MCP `call_tool` arguments matched after ADR-0009 secret redaction, with the raw hash tried first (dual-hash: every call an older replay matched still matches the same record; divergences carry only the redacted digest); `record.tool` boundaries that called a model or tool are served and their nested records consumed as covered (model queue positions skipped in place, nested boundaries transitively; v0.105.0 capsules served without re-capture) — the ADR lists this nested coverage under slice 3; the D10 echo check compares the tool results a replayed request sends back with the recorded ones and reports differences, report-only (owner Q10) | `replay_contract.tool_result_echo`, `model_calls_covered` / `tool_calls_covered`, per-surface `covered`, CLI echo line, `docs/architecture/replay-modes.md#support-matrix` | **experimental** (v0.106.0). No echo check for the Responses API (request input not recorded); a nested call from a raw thread stays unmarked and fails closed; slice 3 framework seams and open questions 7–8 remain |
| 0306 slice 3 (Google ADK) | ADK tool calls recorded and served through ADK's documented `before_tool_callback` short-circuit by `make_tool_plugin()`: one-to-one (the model's `function_call_id`, then name + canonical arguments), fail-closed, `--permissive` and `tool_overrides` gated by the class the plugin declares; failed, state-changing, long-running and nested calls recorded as not servable | `novafabric.adapters.google_adk.make_tool_plugin`, intercepted surface `google.adk.tools.BaseTool` | **experimental** (v0.106.0). Helps only `nova capture python …` workloads: adapter capsules keep a pseudo-command (open question 7, open); OpenAI Agents, LangChain/LangGraph, Pydantic AI, LlamaIndex, CrewAI seams and nested-call coverage planned; recorded ADK tool failures are not served |
| 0306 slice 3 (OpenAI Agents) | Agents SDK function-tool calls recorded and served by `wrap_tools()`, which replaces `FunctionTool.on_invoke_tool` on a copy of each tool: one-to-one (the model's `call_id`, then name + canonical arguments), fail-closed, `--permissive` and `tool_overrides` gated by the class `wrap_tools` declares; calls that made nested model/tool calls (incl. `Agent.as_tool`) or returned non-JSON are recorded as not servable | `novafabric.adapters.openai_agents.wrap_tools`, intercepted surface `agents.FunctionTool` | **experimental** (v0.106.0). An **undocumented SDK seam**, checked against `openai-agents` 0.17.x only (tool timeouts and tool guardrails not probed); only wrapped tools are covered; adapter capsules keep a pseudo-command (open question 7, open). LangChain/LangGraph, Pydantic AI, LlamaIndex and CrewAI seams **planned** |

| 0309 | NovaSeal binds the signing intent inside the signed payload; an edited intent label fails verification; pre-0309 seals report `label-only` | `nova verify` (`signing_intent_status`) | — |
| 0310 | Capsule Merkle root v2 commits to each file's relative path; v1 roots still verify; comment/annotation subjects stay v1 | Evidence Bundle subjects, consent, baselines | — |
| 0311 | SLURM and LSF submit with a minimal environment (`sbatch`/`bsub` no longer copy the shell into the job); `extra_env` is the opt-in. Confirmed on SLURM 23.11 and an OpenLava-family LSF | `--runner slurm\|lsf` | — |
| 0312 | Registry maker-checker signatures verified against a bound signer trust list; `promote direct` into `production` policy-gated | `nova promote propose\|approve\|keygen\|direct` | HTTP/dashboard promote endpoints not yet covered by the protected-stage gate |
| 0313 | NovaSeal log roots versioned; v2 = RFC 9162 tree hash; roots always compared with their tree size; witness checks both sizes | `nova verify`, witness | — |
| 0314 | Per-subject DEK envelope encryption at capture makes `nova pii erase` a real crypto-shred (experimental) | `nova capture --pii-subject` | binary/oversize artifacts, in-process capsules |
| 0315 | Promote signers must chain to a pinned CA; a seal bypass counts only from a policy approver, for its own capsule, by its signed expiry | `nova seal verify\|approve --ca-bundle` | requiring a signed policy when a trust root is pinned |
| — | `nova verify <bundle>.zip` checks `manifest_hash`, DSSE signatures and subjects; `--public-key` pins the signer. `attest-replay --mode exact` refuses an ineligible run. Every write-permitting replay flag goes through the `replay_mutating` policy | `nova verify`, `nova evidence attest-replay`, `nova replay` | — |

### Next — open items left after the v0.108.0 review batch

These are known limits left after the review batch in CHANGELOG `[0.108.0]` (and the defect batch in `[0.107.0]`). Each is
**planned** (no implementation yet) unless marked as an owner decision.

| Item | Why it is open | Status |
|---|---|---|
| Capsule-scoped legal holds | Holds are registry-wide and a subject's DEK covers all their capsules, so **any** active hold defers every PII erasure | planned |
| Retention sweep sees `capsule.yaml` capsules | The sweep enumerates `capsule.json` only, so no retention action reaches capsules NovaFabric writes; enabling it starts real deletion for deployments with bindings | owner decision |
| ~~`nova retention plan/apply` paths under `$NOVAFABRIC_HOME`~~ | **Resolved:** read from `$NOVAFABRIC_HOME/registries/<r>/`, legacy copy still honoured and `nova export-retention` reads the same locations (`cli/export_retention.py`, `retention_collect.py`; re-checked 2026-12-08) | resolved |
| Pin the signer trust list | `NOVAFABRIC_PROMOTE_SIGNERS` / `NOVAFABRIC_HOME` choose the trust list (ADR-0312 Limits); proposal: pin its sha256 in the registry | owner decision |
| Annotation sign-off keys | `eval/annotation_store.py` still creates a keypair on first use | owner decision (which trust list/roles) |
| `extra_env` from the environment | `--runner-option extra_env=K=V` puts the value in `nova capture`'s argv; a bare `extra_env=NAME` would copy it from the submitting shell (needs a CLI ADR). The JSON form is **resolved** (parsed strictly) | planned |
| Capture-level enforcement | `minimal`/`standard` do not reduce capture. `GET /api/policy/capture-level` already says so: it returns `allowlist_enforced: false` and, per level, `enforcement.<level>.enforced` (only `forensic` and `air_gapped` change behaviour) | planned |
| ~~Workload-process capture drops in `capture-health.json`~~ | **Resolved:** the workload hands its drop counts to the orchestrator at exit (`runners/_sitecustomize.py`, `capture/workload_health.py`), merged before the health file is written, labelled unverified; a process that ends with `os._exit` or is killed still loses them (re-checked 2026-12-08) | resolved |
| ~~`openai.DefaultAioHttpClient` double network events~~ | **Resolved in v0.111.0:** the httpx hook claims the one request it sends and the aiohttp hook passes it through, so one call is one wire record and one network event; other aiohttp requests are still recorded. Left: a redirect httpx follows itself records the next hop through aiohttp too (`tests/capture/test_httpx_over_aiohttp_recorded_once.py`) | resolved |
| Hard links inside a capsule | Not detected by exporters (mitigated by `fs.protected_hardlinks`) | documented limit |
| Opt-in dual-approval hold release | ADR-0031 §3 promises "dual-approval if configured"; nothing implements it (release is `admin` now) | planned |
| Erasure replay on restore | **New in v0.111.0:** completed `nova pii erase` / REST / queue erasures log a key fingerprint that restore replays. Erasures logged before that carry none and are counted, not replayed; sweep receipt paths (`erasure_receipt_ref`) are still absolute | works today (v0.111.0); absolute receipt paths planned |
| ~~Rollback evidence survives a SQLite→Postgres migration~~ | **Resolved:** `nova migrate-to-postgres` copies `asset_status_history` | resolved |
| Per-track Alembic version table | Registry keeps `alembic_version`; the MetadataStore track moves to its own version table by an idempotent one-time stamp move that refuses ambiguous states; container init runs both tracks | works today (v0.110.0) |
| Capture tamper sweep under a live child | A process the workload leaves running can re-plant a link after the sweep (refused, never followed; capture may stop with an error) | documented limit |
| Readers verify signatures | List and query views show a re-sealed capsule's own payload; only `nova verify` and the radar reject it | planned |
| ~~`nova seal log verify` CLI read-only~~ | **Resolved in v0.108.0:** it opens the log read-only and exits `3` when none exists | resolved |
| `nova seal bypass --notify <email>` | No email transport exists; the signed status is honest (`pending`) | planned |
| Promote-bundle `--data-dir` default | The CLI defaults to `~/.local/share/novafabric`, `nova serve` to `$NOVAFABRIC_HOME` | planned |
| ~~`capsule_migration` edge type~~ | **Resolved:** `migration_source` is an additive lineage `edge_type` (ADR-0034 §6) | resolved |
| ~~Writers never write through a link~~ | **Resolved:** both writers open the file through `_capsule_fs.open_capsule_member_for_write`, which refuses a symlink (`registry/service.py`, `energy/_attribution.py`; re-checked 2026-12-08) | resolved |
| ~~Collector 500 on an event without `event_type`~~ | **Resolved:** a malformed event is refused with 422 and the batch is not stored | resolved |
| ~~Stream relay in `nova api-proxy` and the HTTP MCP proxy~~ | **Resolved in v0.111.0:** both relay an SSE answer as it arrives (`tests/test_api_proxy_stream_relay.py`, `tests/test_mcp_proxy_http_stream_relay.py`); headers are relayed since v0.108.0. Left: the HTTP MCP proxy proxies POST only (a GET for a server-initiated stream gets 501) | resolved |
| `novafabric-hpc-hub` | The binary is a stub that exits `1` as not implemented (subscribe, sign, publish to Kafka are not written) | future design |
| Streaming evidence-fabric rebuild | `nova collector rebuild` drains the whole JetStream buffer into one in-memory list (`OffsetReplayRebuilder.drain`) before it writes any partition, so its memory grows with the stream. Writing each event to its run partition as it arrives (`rebuild_from_events` already accepts any iterable) is the intended design; nothing implements it yet | future design |
| KMS keystore for the collector's `novaseal_batch_signer` | `keystore_endpoint` is refused: the config has no fields for the mTLS client certificate; only `local_wal` (dev) works | planned |
| `capsule_verified` for unsealed derived exports | Annex IV and NIS2 mark values derived from an unsealed capsule `capsule_verified` (a re-performable derivation, ADR-0197); whether that should require a verifying seal changes five test files and the ADR | owner decision |
| SAML session credential | A verified SAML assertion answers `501 saml_session_unavailable` until the session credential is decided | owner decision |
| ~~`deploy/hpc/epilog.sh` flush~~ | **Resolved in v0.111.0:** checked against natscli 0.5.1, which has no `stream flush` ("expected command but got flush"), so the epilog never flushed anything. It now sends one wall-clock-capped `$JS.API.STREAM.INFO` request, logs the answer and says it drains nothing (`tests/deploy/test_hpc_epilog.py`, under sh, dash and busybox). Still open: nothing creates the per-job stream, and a real drain waits for the leaf node (`novafabric-hpc-hub`, future design) | resolved |
| Lineage JanusGraph batch checks | Need a live graph to reproduce | planned |

### Next — specified, unclaimed, ready to build

*(Nothing currently listed. The three capture adapters that stood here —
**LlamaIndex, Pydantic AI, Haystack**, issues
[#1](https://github.com/MSKazemi/novafabric/issues/1)
[#2](https://github.com/MSKazemi/novafabric/issues/2)
[#3](https://github.com/MSKazemi/novafabric/issues/3) — are **implemented on `main`**:
`src/novafabric/adapters/{llamaindex,pydantic_ai,haystack}.py`, exported as
`wrap_llamaindex` / `wrap_pydantic_ai` / `wrap_haystack`, covered by
`tests/adapters/test_new_framework_adapters.py` and
`test_adapter_manifests_match_the_schema.py` (green). They now carry
reference docs in [`docs/cli-reference.md`](docs/cli-reference.md) §Framework
Adapters, which they had never had — the code shipped undocumented, which is part
of why this row went stale. They appear under Shipped once in a tagged release,
per this file's label rule. Re-derived 2026-09-10; the three issues can be closed.)*

*(The task-scoped `EventRecorder` — ADR-0224 phase 2, issue #7 — previously listed
here as unclaimed, is **implemented on `main`** (2026-08-29, ADR-0224 §D3
Amendment 2): concurrent in-process captures each file into their own capsule,
proven by `tests/capture/test_task_scoped_writer.py`, with the `capture-overhead-gate`
green. It appears under Shipped once it is in a tagged release, per this file's
label rule. Re-derived 2026-09-04.)*

*(**First-run sealing — `nova seal init`** (ADR-0301, **experimental**) shipped in
v0.105.0: an explicit, offline command that creates a local, **self-asserted**
sealing identity (P-256 key + local CA + leaf, managed `novaseal.yaml`), with `--force`
rotation under the same CA, and `nova verify` reporting the signer trust level
(`identity_trust`) plus `--json`. Capture sealing stays **opt-in** — no default change,
so public wording stays "Run Capsules can be sealed and verified". See CHANGELOG
`[0.105.0]`. **Planned** follow-ups: an
`identity_trust` value for `--backend sigstore`; validating `--ca-bundle` chains at an
RFC 3161 `genTime` instead of "now"; an opt-in fail-closed "seal or abort" capture mode
(future design).)*

*(**Erasure queue on the CLI — `nova pii erasure-queue list`** (ADR-0210 P2,
**experimental**, new in v0.111.0): a read-only listing of `$NOVAFABRIC_HOME/erasure.db`, the
queue the dashboard's erasure flow writes. Still **planned** from the same phase: the `/v0`
server mirror with RBAC and tenancy, and re-execution of a DEFERRED request after its
retention window.)*

**New here?** The adapters are labelled
[good first issue](https://github.com/MSKazemi/novafabric/labels/good%20first%20issue)
and each one names the files, the test to add, and what "done" means.

### Later — decided, not scheduled

**Kubernetes runner `secretKeyRef` passthrough** (follows ADR-0270). `extra_env`
values become literal `value:` entries in the `Job` object, so the docs say "do not put
credentials here" — guidance, not enforcement. **First slice implemented
(experimental, new in v0.111.0):** a `secret_env` runner option
(`NAME=SECRET:KEY`) emits `valueFrom.secretKeyRef`, so the pod references a Kubernetes
`Secret` instead of carrying the value; malformed input fails setup, and a container
stuck on a missing Secret or key (`CreateContainerConfigError`) for 30 s fails the run at
setup instead of timing out. Still open: checking that the Secret exists before
submitting, and `extra_env` itself still accepts a credential. Residual risk is recorded in
the project's internal threat model (§Remote Runners) and summarised in
[`SECURITY.md`](SECURITY.md).

**Runner and scheduler context, follow-ups** (ADR-0307 open questions). Capsules now record
the runner, the resolved image digest and the Slurm job (experimental, since v0.105.0). Not yet:
PBS and LSF job ids; the node list and count for `--runner slurm`; the Kubernetes
namespace/pod/node (`host.kubernetes`); pinning `docker run` to the resolved digest instead of
detecting a moved tag; and node names in clear, which needs an owner decision because the
manifest carries no hostname today.

**Durable background jobs, next surfaces** (ADR-0242). `nova jobs list` and `nova jobs status`
read the job store (experimental, read-only); `nova jobs cancel` cancels a queued or running job
(experimental, cooperative: the worker is not signalled). Not yet: the `/v0/jobs`
routes, `job.*` events and `nova_jobs_*` metrics (D5), the Postgres backend (D1), and moving
erasure and other in-process work onto the service.

Broad federation · distributed identity · the 2027 programmes below. Each has accepted
ADRs; none has a target version. See [the decisions index](docs/decisions.md).

### Not planned

Real-time monitoring and alerting · a hosted SaaS · a prompt playground.
[Why](docs/comparison.md#where-novafabric-is-genuinely-the-wrong-choice).

---

## Shipped

> **This table is only updated when a version is tagged**, so that a released row
> always means "released" — see **CHANGELOG `[Unreleased]`** for anything not yet
> tagged. The table below is current through **v0.101.0**.

| Version | Feature | Status |
|---|---|---|
| v0.101.0 | **Enterprise-grade program — ten first slices (ADRs 0240–0249).** Durable background jobs (lease-claimed store + runner; `/v0/replays` state survives restarts and `--workers`); native listener TLS on both servers (fail-closed validation, real-HTTPS-tested); the split-brain-proof writer lease with fencing tokens (Postgres + SQLite twins, live-container-verified); per-tenant KEKs with tenant-scoped revocation; jurisdiction-aware capsule routing (fail-closed placement + the first consumer of the ADR-0077 residency gate); step-up fresh-auth on destructive actions + role mutations joining the hash-chained audit log; the serve/ OpenAPI contract with a shrink-only annotation ratchet (198 routes inventoried); the SLO catalog (gates read thresholds from the published source; measured numbers expire visibly); `docs/support-policy.md` + every CI gate named in the documented release process; and the signed, offline-verifiable air-gap bundle. All additive, opt-in, and labelled; each ADR records its deferred slices. Gate: 11,864 passed / 0 failed, coverage 92.85%. Also in this release, outside the ten-ADR program: the **persistent `nova query` index** (ADR-0225, [#6](https://github.com/MSKazemi/novafabric/issues/6)) — an mtime-validated SQLite cache outside the capsule directory, with the indexer signature coupling that makes a stale cache impossible rather than merely unlikely. See [docs/releases/v0.101.0.md](docs/releases/v0.101.0.md). | **experimental** |
| v0.100.1 | **Release-tag workflow fixes; no library changes.** The container image had been unbuildable since v0.99.0 — `force-include` entries for the canonical JSON Schemas landed with no matching `COPY` in the Dockerfile, the *second* instance of that omission. Invisible locally, because `uv build` on a dev machine has the repo root as its build context; only Docker's narrower context exposes it. Guarded now. Also: the MetadataStore Security Gate installed without `--all-extras` (fifth instance of the BL-022 class — the guard now scans every workflow rather than naming jobs), and `publish-image.yml`'s manual-retry `workflow_dispatch` derived no image tag from a branch, so the escape hatch failed in exactly the case it exists for. See [docs/releases/v0.100.1.md](docs/releases/v0.100.1.md). | **experimental** |
| v0.100.0 | **The release pipeline, CI, and the contributor surface.** v0.98.0–v0.99.0 were tagged but **never reached PyPI** — a blocking SBOM step took the whole build job down for five consecutive releases, so three fixes for released installs never reached a user. Fixed, plus three HIGH-severity CVEs cleared (`cryptography` 48→50, `aiohttp` 3.14.1→3.14.3; the major crypto bump verified against 621 crypto-path tests and the p99 seal gate). CI had been failing three ways: `integration` had run no test since 2026-07-30 (missing `--all-extras`), `web` could not build (Node 20 vs Astro 7's ≥22.12), and `unit` had **never completed** — 30 runs hitting a 15-minute cap that GitHub reports as `cancelled`, so the suite and the 90% coverage gate had not run in CI at all. Postgres migrations could not run as documented (`psycopg2` vs psycopg 3). On the community side: **151 dead public-doc links** fixed and guarded by `make check-links` (the rule: a target must be *tracked by the public git*, not merely exist), public governance docs + RFC process, a 225-entry decisions index, a public architecture map, an honest comparison page, a 15-minute contributor path, devcontainer, CODEOWNERS, issue forms, published response SLAs, and `docs/` published as 48 web pages. See [docs/releases/v0.100.0.md](docs/releases/v0.100.0.md). | **experimental** |
| v0.99.0 | **Packaging hardening + four correctness fixes that were live on released installs.** ADR-0222 moves `duckdb`/`pyarrow`/`python-louvain`/`clickhouse-connect` out of core into extras: a plain `pip install novafabric` drops **412 MB/50 packages → 113 MB/42**, with a degradation contract at every core-reachable call site. Then four defects that a source-tree test run could not see: **three schema validators (Event Envelope v1, batch-import manifest, parent/child capsule) raised `FileNotFoundError` on every `pip install`** because their schemas were never in the wheel — now `force-include`d with packaged-path-first loaders; **~1.5% of API keys could never be rotated or revoked** (`token_urlsafe` gives 1 in 65 ids a leading `-`, which Click parsed as an option); **concurrent in-process captures filed one run's events into another run's capsule** (8 of 9 call sites drove the process-global hooks unguarded — ADR-0224 adds an ownership token, and all 8 adapters now record `metadata.wire_capture`); and **nine schema `$id` collisions** where one identity resolved to two contradicting documents (ADR-0223 — the canonical OAS v1 *targets* are re-identified `-v1.schema.json`; producers are unchanged because ADR-0034 §1 keeps the spec in pre-freeze draft). Plus **ADR-0024's license policy is enforced in CI for the first time** (`scripts/license_gate.py` + `.license-policy.toml`, disjunction-aware, Tier D forbidden outright), the `nova query` DuckDB index build is ~880× faster (columnar Arrow path), and `scripts/` is inside the ruff gate. ADR-0225 records the persistent-query-index design (13× headroom measured); implementation deferred. See CHANGELOG `[0.99.0]`. | **experimental** |
| v0.98.1 | **Documentation audit + a published-claim correction** — full sweep of every doc surface against what v0.97/v0.98 actually shipped. Corrects v0.98.0's deploy-path overclaim (server mode is opt-in via `NOVA_MODE=server`; the **default is still the `--insecure` dashboard**, so that audit finding is advanced-not-closed), an operator-guide section that described SAML as unimplemented when its gate closed in v0.73.0, a false "dashboard is read-only" claim, and developer-guide instructions that predate the tab decomposition. Adds the navigation documentation that never existed (7 groups, `?tab=`/`?sub=` deep links, `g`-key shortcuts), deployment-mode env vars, the new CLI flags, dashboard test tiers, and architecture coverage of the `web/` front end. Version drift fixed in README/CITATION.cff/api-reference/architecture README. See CHANGELOG `[0.98.1]`. Docs only — no code change. | **experimental** |
| v0.98.0 | **Enterprise-readiness + trust surfaces** — server-mode app factory + `nova server start --workers N` (closes the audit's structurally-impossible-workers finding), opt-in Postgres connection pool (ADR-0221) wired through the factory with live `nova_db_pool_*` gauges, request-ID correlation + `--log-format json`, cosign/SBOM/SLSA attestation for published images and wheels, and a container/Helm path that can run `nova server start` with real `httpGet /livez`+`/readyz` probes (opt-in via `NOVA_MODE=server`; the default is still the `--insecure` dashboard, so that audit finding is only partly closed). Six P0 security fixes (bearer token off the logger, CSPRNG audit sampling, fail-closed legal holds, webhook SSRF guard, replay read auth). **Trust-surface views (ADR-0173/0174)** — SVG radar glyph + redaction heat overlay in the Seal tab on the already-shipped endpoints; an unverifiable guarantee renders n/a and is excluded from the claim polygon. Opt-in orphan pruning for the runs index. Dashboard-architecture ADRs re-statused with their deviations recorded. See CHANGELOG `[0.98.0]` + [docs/releases/v0.98.0.md](docs/releases/v0.98.0.md). | **experimental** |
| v0.97.0 | **Dashboard modernization program** — design-system layer (`web/src/components/ui/primitives/`: 14 primitives, tokens v2, lucide icons, 10px type floor), balanced 7-group navigation with stable `g`-key shortcuts (all 29 tab ids unchanged — zero parity churn), monolith decompositions behavior-frozen (ComplianceTab 2,531→81-line `?sub=` hub over `tabs/compliance/`; RunsTab 2,110→327; RegistryTab 1,561→342; shared `PanelScaffold`), big-data UI layer (`useQuery`/`usePaginatedQuery` + ADR-0199 'Showing N of ~M' truncation affordance + DataTable infinite scroll), serve hardening: `/api/tv5/*` auth hole closed (HTTP token + WS host/token pre-accept), Bearer-header auth, hash-then-compare token check, `/v0/replays` reads reader-gated; bounded-pagination retrofit (true keyset `/api/runs/search`, policy tail reads, lineage-edges cursor+truncated, kg-queue/admin/assets limits), ETag/304 on 8 hot polled endpoints, event-loop offload (asyncio.to_thread, sqlite lifecycle in-thread), registry schema DDL once per process. vitest harness in `web/` (55+ tests, previously zero). See CHANGELOG `[0.97.0]` + [docs/releases/v0.97.0.md](docs/releases/v0.97.0.md). New dep: lucide-react (ISC, Tier-A); removed unused `motion`. | **experimental** |
| v0.96.0 | **ADR-0220 follow-up: real per-call NATS events for `nova kg ingest --source nats`** — `capture/orchestrator.py` re-emits each locally-captured model/tool call as a `ModelCallCompleted`/`ModelCallFailed`/`ToolCallCompleted`/`ToolCallFailed` spool event (no `*Started` variant — the source data has one record per completed/failed call). New `spool_sink.emit_call_events_from_capsule()`. Also fixed a second producer/consumer field-shape mismatch: `KGIngestionPipeline.ingest_event()` now reads a real envelope's nested `payload` for `model_id`/`tool_name`/`url`. Verified end-to-end (`tests/kg/test_kg.py::test_real_producer_to_kg_pipeline_end_to_end`) — real producer, real spool envelopes, real pipeline, real KuzuDB store. Event Envelope v1 enum widened additively (4 more values), `.sha256` repinned. See CHANGELOG `[0.96.0]` and [ADR-0220](docs/decisions.md). Zero new required deps. | **experimental** |
| v0.95.0 | **ADR-0220 accepted + implemented (Option A)** — resolves the v0.94.0 NATS event-taxonomy gap: `capture/orchestrator.py`'s real event producer now emits canonical `RunStarted`/`RunCompleted`/`RunFailed` (was `run.start`/`capsule.finalize`) and threads `parent_run_id` through, so `nova lineage consume` derives real `SPAWNED_BY` edges from real captured runs — verified by a new producer-to-consumer end-to-end test. The investigation found the original "Go vs. Python taxonomy" framing was itself wrong: the Go collector's `EventType` constants were dead code; the real mismatch was within Python. Event Envelope v1 schema widened additively (4 new enum values, `.sha256` repinned); `EndpointRouted` added to the canonical `CapsuleEventType` enum. Also: PAR-ADR-002 resolved (BDFL kept the shipped 86400s/24h `pending_parent_timeout` default over the spec's 300s — see the internal sign-off record); a missed `pyproject.toml` version bump from v0.94.0's release commit was caught and fixed. See CHANGELOG `[0.95.0]` and [ADR-0220](docs/decisions.md). Zero new required deps. | **experimental** |
| v0.94.0 | **Backlog-audit batch: `nova lineage consume` daemon, ADR-0219 KuzuDB bulk-COPY (write-path bug fix + published throughput benchmark), multi-TSA RFC 3161 fallback (REG-ADR-007), `nova doctor --check-scheduler` (PAR-ADR-003 OQ-06), pgBouncer mutant-leak test fix, cross-batch NATS dedup fix (SCALE-ADR-001)** — see CHANGELOG `[0.94.0]` for full detail. Also documented a real, unresolved gap rather than hiding it: no in-repo NATS producer spoke the event taxonomy either lineage or KG consumer expected (ADR-0061/ADR-0220, proposed at the time) — **resolved in v0.95.0**. Zero new required deps. | **experimental** |
| v0.93.0 | **Counterfactual root-cause search (ADR-0101 §NF-018, completes the NF-017/018 pair)** — `diagnose/verify.py`: `search_root_cause` sweeps the §NF-019 causal-root candidates in their existing shallowest/earliest-ranked order — the pruning the ADR called for over a naive linear sweep — driving a bounded (default 8, ceiling 50) number of zero-token mocked intervention replays until one confirms an outcome flip; every attempt is recorded so the search is auditable. Also ships §NF-020: a top-level `taxonomy` field on both `HypothesisVerification` and the new `RootCauseAttempt`. Exposed as `nova diagnose --search-root-cause [--max-interventions N]`. Reuses the shared `_verify_step` replay-driving core with `--intervene` (NF-017) — no duplicated orchestration. ADR-0101 moves to fully accepted; only NF-021's semantic conflicting-claim half stays future design. Zero new deps. | **experimental** |
| v0.92.0 | **Span-level claim grounding audit (ADR-0101 §NF-021, structural)** — `diagnose/claim_audit.py`: `audit_claims` classifies model spans as claims + tool spans as evidence over the span tree and marks a claim `ungrounded` when no evidence precedes it on the answer path — a deterministic, no-NLP hallucination-**risk** finding (not a semantic verdict). Reuses the diagnose step loader; composes with the v0.90.0 causal-graph attribution; feeds the ADR-0099 eval layer. Conflicting-claim (semantic) half deferred. Zero new deps. | **experimental** |
| v0.91.0 | **x509 certificate-pinned offline signing identity (ADR-0055 `x509` profile)** — `trust/novaseal/x509_identity.py`: `X509SigningIdentity` signs with a long-lived ECDSA-P256/RSA key and embeds the operator X.509 cert; `verify_x509_signature` verifies **offline** by checking the embedded cert is in the operator's **pinned trust set** (SHA-256 fingerprint = the trust anchor) then verifying the signature under the cert's public key — `cryptography` primitives only, no hand-rolled crypto, no CA path-building. Full CA-bundle validation + the sigstore/Fulcio/Rekor profile stay future design. Integrates with NovaSeal. Zero new deps. | **experimental** |
| v0.90.0 | **No-LLM causal-graph back-trace attribution (ADR-0101 §NF-019/§NF-022)** — `diagnose/causal_graph.py`: `causal_root_candidates` reconstructs the span parent/child causal graph and back-traces **root failure nodes** (a failing node with no failing ancestor is a causal root), deterministic and LLM-free, ranked; every candidate is verification-gated `unverified` (NF-022 — a ranked candidate, never a proven root cause, until the replay half runs). Complements the ordinal ADR-0084 `attribute_failure`; reuses its step loader + taxonomy. NF-017/018 replay confirmation deferred (ADR-0086 engine). Zero new deps. | **experimental** |
| v0.89.0 | **`nova export-compliance` CLI cohort (ADR-0107 exporters)** — `cli/export_compliance.py` surfaces four shipped exporters as a Typer group: `genai-profile` (capsule-driven, integrates `NISTAIRMFReporter`), `iso42001`, `gpai53`, `pmm` — each reads a capsule or JSON input and writes report JSON. Dashboard command registry (288 commands) + ADR-0200 parity classification regenerated; both coverage guards green. CLI only parses/serialises; exporter logic stays in `compliance.export`. Zero new deps. | **experimental** |
| v0.88.0 | **NIST GenAI + CSA Agentic profile mapper (ADR-0107 §NF-097) — completes ADR-0107** — `compliance/export/genai_csa_profile.py`: `build_genai_csa_profile` **extends** the shipped `NISTRMFReport` to the NIST GenAI Profile's four focus areas (auto-evidenced from the base report's RMF-function scores) + the CSA Agentic subcategory actions, each `evidenced`/`not_evidenced`/`declared` with an ADR-0197 provenance. **All ADR-0107 exporters now shipped** (NF-090/091/093/094/095/097 pure-code; NF-092 via `AnnexIVExporter`). Zero new deps. | **experimental** |
| v0.87.0 | **GPAI Art. 53 Model Documentation Form exporter (ADR-0107 §NF-093)** — `compliance/export/gpai53.py`: the Art. 53(1) documentation as a **hash-chained sealed revision history** — `build_gpai53_form`/`append_revision` seal each material change (canonical digest via the shared `_hashutil` + `prev_digest` link), `verify_history` rejects a silent edit or broken link, each revision carries a **10-year `retention_until`**, and `diff_revisions` gives a field-level diff. **Completes ADR-0107's pure-code exporter set** (NF-090/091/093/094/095; NF-092 via `AnnexIVExporter`); only NF-097 stays future design. Zero new deps. | **experimental** |
| v0.86.0 | **EU AI Act Art. 50 marking log + dual-layer C2PA/SynthID receipt (ADR-0107 §NF-094)** — `compliance/export/art50_marking.py`: `build_marking_log` logs each AI-disclosure event, and `attach_synthid_presence`/`verify_synthid_assertion` carry + read back a **SynthID-presence assertion inside the shipped ADR-0074 C2PA manifest** — NovaFabric records/verifies the assertion but **never generates or embeds SynthID** (verify-only). `build_dual_layer_receipt` bundles both layers. Fourth ADR-0107 exporter; integrates with the shipped `C2PAManifestExporter`; NF-093/097 stay future design. Zero new deps. | **experimental** |
| v0.85.0 | **EU AI Act Art. 72 post-market-monitoring generator (ADR-0107 §NF-091)** — `compliance/export/pmm.py`: `build_pmm_report` compiles a PMM report from monitoring findings, and a finding crossing the serious-incident threshold produces a *referred* `Incident` built from the **shipped ADR-0088 model** so the existing `DeadlineClock` governs its Art. 73 deadlines — a genuine integration that **reuses** the incident/clock machinery instead of duplicating it (a serious finding without a classification fails closed). Third ADR-0107 exporter (after NF-090/NF-095; NF-092 served by `AnnexIVExporter`); NF-093/094/097 stay future design. Zero new deps. | **experimental** |
| v0.84.0 | **ISO/IEC 42001 + 42005 evidence exporters (ADR-0107 §NF-095)** — `compliance/export/iso42001.py`: `build_iso42001_mapping` binds a declared ISO 42001 control catalog to the governance evidence present for a capsule (each control `evidenced`/`not_evidenced`/`declared` + an ADR-0197 `evidence_source`, reusing the ADR-0087 criterion→evidence pattern), and `build_iso42005_impact_assessment` emits a structured 42005 impact-assessment skeleton (six canonical sections, capsule-sourced vs operator-declared). A pure projection — binds evidence, never fabricates it. Second ADR-0107 exporter shipped (NF-090 was first; NF-092 served by the existing `AnnexIVExporter`); NF-091/093/094/097 stay future design. Zero new deps. | **experimental** |
| v0.83.0 | **Multi-region log sovereignty — jurisdiction site-seals + residency policy (ADR-0077, first slice)** — `compliance/sovereignty.py`: `issue_site_seal`/`verify_site_seal` give a **signed jurisdiction claim** (an Ed25519 signature verified against the key registered for the jurisdiction the seal *declares* — an `EU` seal made with any other key is rejected), which is not proof of where data physically is ([assurance levels](docs/ops/data-residency.md#what-each-level-of-assurance-needs)); `ResidencyPolicy`/`check_cross_jurisdiction_read` return a read-side decision (directional grants, deny by default). Verifiable offline, no infra. Ninth greenfield ADR accepted (verifiable slice); the capture-time metadata field, per-region storage routing, and lineage-jurisdiction filter stay future design and consume this format with no change. Zero new deps. | **experimental** |
| v0.82.0 | **Crypto-agility hybrid-signature envelope (ADR-0072 Phase 1)** — a payload signed under multiple algorithms in one envelope + a pluggable registry (Ed25519 today; ML-DSA drops in with no format change) + `sign_hybrid`/`verify_hybrid` with any/all policies and forward-compatible skipping of unknown algorithms. The post-quantum-transition core; the ML-DSA signer is library-gated (~2027). Eighth greenfield ADR accepted (agility slice). Zero new deps. | **experimental** |
| v0.81.0 | **W3C `did:key` + Verifiable Credentials for agent identity (ADR-0075)** — self-certifying Ed25519 `did:key` (base58btc+multicodec, no-network resolution) + a VC model with issue/verify (proof over canonical credential + expiry; rejects tamper/wrong-key/expired). Composes with the ADR-0106 delegation chain. Seventh greenfield ADR accepted (first slice). Zero new deps (base58btc stdlib-only). | **experimental** |
| v0.80.0 | **EU AI Act Art. 12 automatic-logging conformance exporter (ADR-0107 NF-090)** — render-from-sealed-facts mapper of a run capsule's captured evidence to the Art. 12 record-keeping requirements, each marked complete/missing with an ADR-0197 `evidence_source` (capsule_verified/operator_asserted/unverifiable). Renders evidence, never certifies. Sixth greenfield ADR accepted (NF-090 slice; six sibling exporters remain future design). Zero new deps. | **experimental** |
| v0.79.0 | **Merkle Mountain Range append-only log (ADR-0110 §NF-051 D14)** — append-optimized accumulator: O(log n) state (peaks), bag-of-peaks root, O(log n) inclusion proofs + pure verifier; provably append-only (old proofs verify against later roots). The proof-structure foundation for cross-node ordering commitments; the signing + Slurm consolidation remain future design. Fifth greenfield ADR accepted (D14 slice). Zero new deps. | **experimental** |
| v0.78.0 | **Reproducible-build eval provenance manifest (ADR-0100 §NF-023)** — content-addressed pin of an eval suite's full closure (container digest, kernel flags, seeds, dataset hashes) + `verify_eval_closure` that pinpoints exactly which element diverged. Pure hashing, no GPU. Fourth greenfield ADR accepted (NF-023 slice; GPU bitwise-attestation parts remain future design). Zero new deps. | **experimental** |
| v0.77.0 | **Fine-grained lineage v2 — row + transformation facets (ADR-0109 NF-061/062)** — additive `transform` (content-addressed operation digest) + `rows` (hashed row keys, bounded) facets on the existing `LineageEdge.facets` field. Privacy invariant: hashes/names, never values; fail-open; round-trip. Third greenfield ADR accepted (first slice, verifiable half). Zero new deps. | **experimental** |
| v0.76.0 | **Provable delegated authority — "acted-as" delegation chain (ADR-0106 §NF-084)** — signed `user → agent → sub-agent` capability chain + a verifier enforcing authenticity, key/identity linkage, **scope attenuation** (no privilege escalation), and expiry monotonicity. Returns the effective principal + scope. Second greenfield ADR accepted (first slice). Zero new deps (Ed25519 via cryptography). | **experimental** |
| v0.75.0 | **Verifiable transparency log — checkpoint + witness cosigning (ADR-0097 §NF-042/043)** — a first greenfield slice: C2SP-style checkpoint note + `tlog-witness` cosigning (a witness cosigns only a verified append-only extension; split views refused) + K-of-M quorum verification. The anti-split-view core, built on the existing MerkleLog consistency proofs. ADR accepted (first slice); tiles/monitor/COSE-receipts are later slices. Zero new deps. | **experimental** |
| v0.74.0 | **Security review + fix (ADR-0185 envelope encryption / cloud KMS)** — a delegated-authority audit found and fixed a real gap: cloud-KMS unwrap failures (botocore/Azure/GCP SDK exceptions, not `InvalidTag`) now surface a clean typed `DekUnwrapError` instead of leaking a raw SDK exception. Rest of the module reviewed sound. | **experimental** |
| v0.73.0 | **SAML SSO assertion consumption — ADR-0138 §D5 gate resolved (experimental, opt-in)** — signxml (Apache-2.0, whole tree Tier-A, no native libxmlsec1) clears the license gate; `server/saml_verify.py` adds the XXE-hardened + XML-DSIG-verifying V1/V2/V10 layer, wiring the login/ACS routes into the existing V3–V9/V11 policy. Off by default (`experimental_acs_enabled`), SecArch review still required pre-production; XML-DSIG never hand-rolled. `novafabric[saml]` extra. | **experimental** |
| v0.72.0 | **Azure Key Vault + GCP Cloud KMS envelope-wrapping backends (ADR-0185)** — completes the cloud-KMS trio (`AzureKvWrappingBackend`, `GcpKmsWrappingBackend`) alongside v0.71.0's AWS backend; wired into `envelope_encryption`, verified via injectable in-memory SDK-contract fakes (live runs need cloud credentials). No new runtime deps. | **experimental** |
| v0.71.0 | **AWS KMS envelope-wrapping backend (`AwsKmsWrappingBackend`, ADR-0185)** — the AWS branch of the KMS DEK-wrap path (previously planned/infra-gated) implemented via KMS Encrypt/Decrypt, wired into `envelope_encryption`, verified end-to-end against an in-process AWS mock (moto, Tier-A dev dep). Azure/GCP wrap paths remain planned. | **experimental** |
| v0.70.0 | **`JanusGraphLineageStore` verified + 2 bugs fixed (ADR-0053)** — first live verification of the Gremlin backend via testcontainers surfaced and fixed the GraphSON-serializer crash and the missing `.emit()` in provenance/blast_radius. **All four at-scale lineage backends (Kuzu, Postgres, AGE, JanusGraph) now implemented + verified; zero lineage-backend stubs remain.** | **experimental** |
| v0.69.0 | **`AGELineageStore` — Apache AGE openCypher lineage backend (ADR-0053)** — the `age.py` stub is now a real backend (AGE property graph, openCypher variable-length paths), testcontainers-parity-tested vs SQLite against the `apache/age` image. Three at-scale backends now exist (Kuzu, Postgres, AGE); only the JanusGraph stub remains (redundant). Zero new deps. | **experimental** |
| v0.68.0 | **`PostgresLineageStore` — Phase 6 at-scale lineage backend (ADR-0053)** — the `NotImplementedError` stub is now a real psycopg3 recursive-CTE backend on plain PostgreSQL (no Apache AGE), behaviourally parity-tested against `SqliteLineageStore` via testcontainers. The 10M-edge p99<500ms benchmark remains a *promotion* gate; the AGE backend remains stubbed. Zero new deps. | **experimental** |
| v0.67.0 | **`@novafabric/sdk` evidence-bundle helpers (ADR-0194)** — closes the SDK's last README-flagged "planned" lane: `exportEvidence` / `getEvidenceBundle` / `downloadEvidenceBundle` over the `/v0` evidence surface, typed against `EvidenceExportRequest` / `BundleSummary`; ZIP download returns a `Uint8Array`. Zero new deps, dual ESM+CJS. | **experimental** |
| v0.66.0 | **ADR-0197 phase 2 — `evidence_source` marking across all thirteen pure-projection compliance families** (Part 11, SR 11-7 model risk, DSAR, FOIA, whistleblower, transparency register, Annex VIII, public-sector disclosure, RAI scorecard, control attestation, citizen explanation, accessibility, election/public-incident). Each is `operator_asserted` with checked gaps `unverifiable`; a supplied capsule ref is never reported `capsule_verified` until a collector re-performs the binding. New `source_for_status()` helper. Experimental, additive, zero new dependencies. | **experimental** |
| v0.65.0 | **`evidence_source` provenance marker for compliance exports (ADR-0197, first slice)** — field-group compliance exporters (`export-annex-iv`, `export-nis2`, incident AIM/DORA projections) now tag every field-group `operator_asserted` / `capsule_verified` / `unverifiable`, so a regulated consumer can tell an operator assertion from a capsule-verified fact. `capsule_verified` carries a re-performable `sha256:` reference (I-3); the marker is additive/optional on the wire. Plus two OpenAPI file-download routes gain `response_model=None`. All experimental, additive, local-first, zero new dependencies. | **experimental** |
| v0.64.0 | **Four-cohort integration (ADRs 0198–0217, first slices)** — backup full coverage + signed coverage table + key dual opt-in + automated pg restore + manifest-only WORM profile (0216/0217); top-10 must-haves: Python client SDK, ingest hardening, FTS5 `nova search`, webhooks, keyset pagination + delete, `nova import`, usage metering/quotas, `capture.record` wiring, real REST erasure, schema-skew guard + `db upgrade --track` (0202–0211); graph intelligence: `nova lineage metrics/root-cause/export-graph` + `nova insights` (0212–0215); dashboard program phases A+B: SVG chart engine, report HTML/PDF, chart export, scale slices, parity guard, export registry (0199–0201); device-grant hardening + pinned JWT algs (0198). All experimental, additive. | **experimental** |
| v0.63.0 | **Enterprise-audit second slices (ADRs 0192–0194)** — notification adapters (Slack/PagerDuty/email renderers over the alert webhook core) + dashboard **Alerts tab** (`/api/alerts/recent`, severity-coded feed); API-key **rotation** with bounded overlap + coarse `last_used_at` + the `/v0/api-keys` REST resource + a read-only Admin console **API-keys panel** (`/api/admin/api-keys`); TypeScript SDK `submitScore()` + `otlpTraceEndpoint()` helpers + a path-scoped `sdk-ts` CI lane. All experimental, additive, off/opt-in by default. | **experimental** |
| v0.62.0 | **Audit-closure release — enterprise-audit fixes + ADRs 0191–0195 first slices** — SIEM egress (`nova audit-log export`, OCSF/JSONL, chain-verified, deny-by-default redaction; ADR-0191); operational alerting (`ops.*` family with severity/dedup/allowlist over the ADR-0137 emitter, quota source wired, default OFF; ADR-0192); API keys (`nova server api-key`, `nvfk_` hashed shown-once RBAC-scoped + scanner rule; ADR-0193 Track 1); TypeScript SDK (`@novafabric/sdk`, generated types + drift gate, zero-runtime-dep client; ADR-0194); FIPS 140-3 posture in SECURITY.md (ADR-0195, docs-only). Audit defect fixes: SSE 10k watermark tracker, WS drop-oldest backpressure, /tmp health ownership check, visible capture loss (`capture-health.json`), bounded file serving, `/api/runs` keyset cursors, nightly Postgres/MinIO scale-test CI tier, dashboard Analytics tab (`/api/analytics/summary`). Docs: 26 CLI-reference sections + drift guard + 10 new guides. Supply chain: mcp 1.28.1 (3 HIGH), vite fix, Go 1.26.5, openapi dangling-$ref fix. | **experimental** |
| v0.61.0 | **Enterprise-readiness cohort (ADRs 0178–0189, first + second slices)** — secure-by-default local server auth (auto-generated bearer token; `--insecure-no-auth` explicit + audited; ADR-0184); organizations / workspaces / service accounts over the unchanged `tenant_id` RLS key (ADR-0178); SCIM Groups→role mapping with provenance-safe reconciliation + Group `PUT` + `nova server scim-map-group` (ADR-0139/0190); self-observability — Prometheus `/metrics`, `/livez`/`/readyz`, `/v0/version`, opt-in self-tracing (ADR-0182); `nova backup create/verify` + `nova restore` with DSSE-signed manifests, pg profile, crypto-shred replay (ADR-0181); `nova support-bundle` allowlist-only diagnostics (ADR-0187); in-process rate limiting + storage quotas, default off (ADR-0179); opt-in envelope encryption at rest, KMS-wrapped per-object DEKs, encrypt-before-WORM (ADR-0185); blocking pip-audit gate + Dependabot + trivy + CVE SLAs (ADR-0186); RFC 9745/8594 deprecation/sunset mechanism + register + drift gate (ADR-0188); HA single-writer active-passive posture + expand-contract N/N+1 migration release gate (ADR-0180); serve→server consolidation begun with ratcheting route guard (ADR-0183); trust surfaces `nova merkle-tree`/`trust-radar`/`redaction-xray`/`passport` (ADRs 0172/0173/0174/0149); WORM-report signing honesty (backlog A5). Security-Architect review remains a pre-production blocking condition for 0178/0184/0185/0186. | **experimental** |
| v0.60.0 | **Full-CLI dashboard + streaming object store + PROV-N + OTLP/protobuf** — CommandsTab covers the complete `nova` CLI via a generated, CI-guarded command registry (copy-only builder, ADR-0027 Layer C); `WormAdapter.iter_objects` streaming listing + bounded-memory disaster-recovery rebuild (ADR-0175); `nova lineage export-prov --format prov-n` W3C PROV-N export (ADR-0176); OTLP/protobuf trace ingest on `POST /api/otlp/v1/traces` with the `novafabric[otlp]` extra (ADR-0177); DuckDB `query_lineage_summary` true multi-hop blast radius (cycle-safe recursive CTE); feature-tour §22–25 + `examples/prompt-and-analytics/`. | **experimental** |
| v0.59.0 | **Observability-parity cohort first slices (ADRs 0112–0141) + interop & forensics** — prompt lifecycle (immutable content-addressed prompt registry, composition, deployment labels), typed score configs + annotation queues + external score API + capsule comments + experiment harness, session capsules + agent execution graphs + multi-modal capture + tool-schema validation, offline analytics (`nova query`/`view`/`trend`/`pricing`), retention sweeps + PII-masking pipeline + budget gates + lifecycle webhooks + SCIM provisioning + partial SAML SP, single-file HTML capsule viewer + signed batch export + OTLP/HTTP GenAI ingest + Inspect-AI import/export + intervention-verified failure attribution. | **experimental** |
| v0.58.0 | **Container image + Helm chart publishing** — NovaFabric now ships to three install channels from the public repo, each cut from a single `v*` tag: a multi-arch (`amd64`+`arm64`) runtime image to **GHCR** (`ghcr.io/novafabric/novafabric`, OIDC — no stored secret) with an optional Docker Hub mirror (`kazemi/novafabric`, gated on `DOCKERHUB_TOKEN`), and a first-party **Helm chart** (`deploy/helm/novafabric/`, `nova serve` + Postgres, non-root defaults) packaged as an OCI artifact to `oci://ghcr.io/novafabric/charts`. All publish jobs guarded to the public repo. No package/CLI/schema/API change. | **works today** |
| v0.57.0 | **Web — search & AI-crawler visibility pass** — the marketing site (`novafabric.ai`) gains the discoverability surface it lacked: a build-time `sitemap` (`@astrojs/sitemap`), `SoftwareApplication`/`Organization`/`Offer` JSON-LD structured data on the landing page (only page-visible facts asserted), a `robots.txt` with an explicit answer-engine crawler allowlist (`OAI-SearchBot`, `ChatGPT-User`, `Claude-SearchBot`, `Claude-User`, `PerplexityBot`, …), and an `llms.txt`. Website-only — no package/CLI/schema/API change. | **works today** |
| v0.56.3 | **App-wide bug audit — 10 confirmed defects fixed** — replay `semantic`/`exact` read the wrong record keys (similarity always 1.0 / never exact-eligible); lineage `blast_radius`/`provenance`/`replay_chain` recursive CTEs lacked cycle guards (hang on cyclic graphs); Merkle `verify_inclusion_proof` ignored `tree_size` (phantom-index soundness gap); `/topology/stream` WebSocket bypassed token + host auth; 5 KG endpoints leaked SQLite connections; `scan-secrets` 500'd on an unknown severity; diff crashed on an `outputs/` subdirectory; NIST-RMF + GDPR-RoPA read wrong (underscored) filenames/schema so present evidence read as missing. Regression tests added. Documented-but-unchanged v0.1 limits (timestamp degrade-tolerance, SoD bypass allowlist, daemon fork races) noted in CHANGELOG. | **experimental** |
| v0.56.2 | **Dashboard fix — hide always-empty "Children" tab on non-distributed runs** — the parent/child detail tab rendered on every run and always read "No child runs" for ordinary single-process captures; it now appears only for real distributed parent/worker capsules. | **experimental** |
| v0.56.1 | **Dashboard fixes — clean console + correct Art.73 clock** — `GET /api/seal/policy` (serve) returns 200 `configured:false` instead of 404 when no policy is signed (no more per-load console error); the Incidents tab shows a static `✓ filed` marker (not a live ticking countdown) for `reported`/`closed` incidents. | **experimental** |
| v0.56.0 | **Accountability Spine deepening** — custody-record evidence binding (modelled on FRE 902(14); a court decides admissibility), measured-energy path, EU AI Act Annex IV, and a dashboard Accountability-Spine tab + energy/ledger/safety-case serve endpoints (ADRs 0093/0094/0095). | **experimental** |
| v0.55.0 | **Accountability Spine cores + dashboard CLI-coverage + slice-C spool forwarder** — three threads consolidated onto `main`. (1) **Accountability Spine** (ADRs 0093/0094/0095, experimental): `nova energy` Energy-Anchored Action Receipts (measured-or-declared-unknown joules/carbon → Seal; RAPL/NVML/Slurm-sacct; ADR-0093), `nova ledger` + replay-attestation Adversary-Anchored Ledger (per-stream sidecar hash chains, DSSE checkpoints, determinism certs + Rego gate; ADR-0094), `nova safety-case` Evidence-Grounded CAE compiler (no naked claims, κ/Wilson-driven backing; ADR-0095). (2) **Dashboard CLI-coverage + 10x**: 5 new tabs (Eval, Risk, Storage, Incidents w/ live Art.73 clock, Ops) + Seal-Ratchet + Evidence-Assertions panels surfacing ~30 previously CLI-only commands via ~14 new serve routes (safe-mutations-gated); shared toast/useMutation/DataTable/TabShell/URL-tab/palette-search frontend foundation. (3) **Slice-C spool forwarder** (ADR-0092): `SpoolSink` + `nova capture --emit-spool` + Go `novafabric-spool-forwarder` (drain→JetStream, at-least-once). | **experimental** |
| v0.54.0 | **`nova capture --fast-emit` — import-deferred hook install (ADR-0092 slice B)** — the default path imports every present SDK (`openai`, `mcp`, `requests`, …) at workload startup purely to patch it (~717 ms openai / ~340 ms mcp, paid even when unused). `--fast-emit` (also `CaptureOrchestrator(fast_emit=True)` / `NOVAFABRIC_FAST_EMIT=1`) registers one-shot `sys.meta_path` post-import callbacks so each SDK is patched only if/when the workload imports it; unused SDKs are never imported by capture, and the `EventRecorder`/pydantic models load lazily on first event. Measured (warm-fs, orchestrator, 4-run median): compute-only workload 2068 → 464 ms (−78 %); `import openai` workload 2223 → 1509 ms (−32 %) — win scales inversely with SDK usage. Fidelity unchanged (real-subprocess test); pure stdlib; fail-open; excluded from daemon delegation. 12 tests. | **experimental** |
| v0.53.0 | **Capture-side `record_*` API for the extended event taxonomy (ADR-0082 wiring)** — v0.49 landed the `CapsuleEventType` members + Pydantic models but deferred capture-side emit; this adds the public `EventRecorder` methods agents call to emit them: `record_state_transition`, `record_memory_operation`, `record_guardrail`, `record_evaluator`, `record_reranker`, `record_vector_retrieval` (last selects `VectorRetrieval{Started,Completed,Failed}` by `phase`). Each writes a dedicated `event_type`-tagged JSONL stream via `_append_typed`; same fail-open contract as `record_file_event`/`record_network_event`/`record_human_approval`. 6 tests, no new deps, no CLI change. | **works today** |
| v0.52.0 | **Warm capture daemon — resident emitter, slice A (ADR-0092, extends ADR-0020, realizes SI-2)** — opt-in prefork `AF_UNIX` daemon (`nova daemon start\|stop\|status`) imports `novafabric` once and serves each run from an `os.fork()` worker ("one run = one process, one capsule = one writer"), removing the per-run orchestrator cold-start. Stdlib-only `novacap` thin client (SCM_RIGHTS stdio passing; auto-fallback to direct `nova capture --no-daemon`); `nova capture --daemon/--no-daemon` with a plain-only delegation guard. UID-checked socket (`SO_PEERCRED`, 0600), no network listener, no new deps, Linux only. Measured (warm-fs): `/bin/true` capture 593.9 ms → 209.6 ms (−64.7 %); daemon capsule structurally identical to direct. Honest boundary: removes orchestrator import (#1) only — the workload's own hook-install import (#2) is unchanged → slice B (spool-light client). | **experimental** |
| v0.51.0 | **Collector productization slice + SPK-COL spike closure (ADR-0020 Accepted)** — (1) `nova collector rebuild`: offset-replay rebuild of the run_id-keyed JetStream buffer (SI-1, proven by SPK-COL-1 PASS 3/3) with per-run digests + order checking. (2) `deploy/collector-arrow/` OTel-Arrow wire profile (SI-3, proven by SPK-COL-3: 31.5% egress reduction, bounded burst RSS). (3) SPK-COL-2 hot-path number: +0.36%/call at 100ms calls. (4) ADRs 0086–0090 + 0041 v0.2 Accepted (Wave-2 slices shipped v0.50.0). (5) 43-test serve coverage campaign. Full resident-emitter collector rework remains the Phase-2 feature branch. | **experimental** |
| v0.50.0 | **SOTA gap-closure Wave 2 — first slices (ADRs 0086–0091 + ADR-0041 v0.2)** — (1) Intervention (counterfactual) replay (gap-005, ADR-0086): 5th replay mode, `InterventionSpec` event substitution + check-functions, diffable hard-marked output capsule. (2) Evidence completeness assertion + criterion→evidence bindings + DSSE re-performance attestation (gap-008, ADR-0087): `nova evidence completeness/bind/attest-replay`, three new in-toto predicate types. (3) Incident record + EU AI Act Art. 73 deadline clock (15/10/2-day, anchored at awareness) + OECD AIM export (gap-010, ADR-0088): `nova incident open/list/status/export`. (4) Forward-secure per-node key ratchet (gap-015, ADR-0089): HKDF epoch chain, secure-erase rotation, epoch-pubkey registry with rollback detection, `nova seal ratchet`. (5) Merkle log consistency proofs (gap-001 slice, ADR-0041 v0.2): O(log n) offline verifier on SQLite+Postgres logs, `nova seal log verify --consistency`. (6) Column-level lineage facets (gap-003 slice 1, ADR-0090): stdlib SQL extractor, `--with-facets`. eBPF capture (gap-012, ADR-0091) recorded as future design; collector (gap-002) stays spike-gated. | **experimental** |
| v0.49.0 | **SOTA gap-closure Wave 1 (6 capabilities, ADRs 0081–0085 + 0080 Accepted)** — (1) `nova promote direct --significance-gate` (gap-004): opt-in Wald-SPRT regression gate; noise and inconclusive evidence never block. (2) CloudEvents v1.0 envelope interop (gap-009, ADR-0081): `to_cloudevents()`/`from_cloudevents()` route evidence events through any CloudEvents-aware broker; extension attributes byte-compatible with the Go collector. (3) Extended span taxonomy (gap-011, ADR-0082): 8 new `CapsuleEventType` members (25 → 33) with Pydantic models — state transitions, memory ops, guardrails, evaluators, rerankers, vector retrieval. (4) Hot in-memory lineage impact index (gap-013, ADR-0083). (5) `nova diagnose <run-id>` failure attribution over the lineage graph (gap-006, ADR-0084). (6) `nova export-system-card` sealed system/audit cards + eval version pinning (gap-014, ADR-0085). Plus salvaged e2e contract tests for ErrorBoundary + managed SSE reconnect. | **experimental** |
| v0.48.0 | **Dashboard 10x (performance · reliability · scale · UX)** — (1) All 20 dashboard tabs code-split (`React.lazy`/`Suspense`, per-tab chunks) with per-tab `ErrorBoundary` crash isolation. (2) `CommandPalette` (⌘K/Ctrl+K) fuzzy navigation. (3) `usePolling` visibility-aware refresh hook; `Skeleton` loading states. (4) Managed SSE reconnect (`openManagedRunStream`, capped 1s→30s backoff with live connection state). (5) Backend scale: `/api/assets` SQL `LIMIT`/`OFFSET` pagination with column projection (`list_assets_paginated`); composite `(status, created_at DESC)` index on `runs_cache`; `_StatsCache.get_or_compute()` double-checked locking; cache-first run-history/cost-burn reports with filesystem fallback. (6) Web typecheck gate restored: TS6 `baseUrl` config error had been masking 8 real type errors; all fixed, `tsc --noEmit` green. | **experimental** |
| v0.47.0 | **Topology readability + evidence-grade gating primitives** — (1) Topology dashboard 5-mode view switcher (Cluster 2D force default, Call-graph dagre, Treemap, Table, 3D experimental); label declutter, +/−/Fit zoom, degree-0 singletons collapsed into one "misc" super-node, deterministic Louvain. (2) `novafabric.eval.significance` (gap-004, ADR-0080): `wilson_interval()` + `sprt_bernoulli()` three-valued SPRT verdicts for noise-robust regression gates. (3) `env.lock` optional `hardware.inference` block (gap-007) from the `NOVAFABRIC_INFERENCE_*` env contract — separates environmental drift from behavioral regression in replay/diff. (4) SPK-COL-1/2/3 collector spike records (gap-002, ADR-0020 gate). (5) FIX: promote policy gate now receives `eval_score` + `asset_type` (real OPA denied all promotions; NoopEngine allowed all — neither enforced the gate); 0.90 threshold scoped to agents. Also v0.46.1 (same day): mypy strict 85→0, Sigstore signer ported to sigstore-python 4.x (real runtime bug), CI typecheck job vs --all-extras. | **experimental** |
| v0.46.0 | **Dashboard parity gap closure** — fresh audit of all ~80 `nova` commands against the serve route table; 12 CLI capabilities gained dashboard equivalents (12 new REST endpoints, 161 total; 12 panels across 7 tabs): `eval list`/`eval run`, `policy list`/`policy sign`, `classify list-vocabularies`/`classify run` (manual), `aibom generate [--all]`, `ingest-capsule`, `run show --with-children` (capsule tree), `run lineage` (edge-type filter), `lineage-store profile`, `scan-secrets [--fail-on]` (PASS/FAIL gate). 39 new serve tests. Also fixed stale `.venv` shebangs from the repo move (quality gates were silently running against the old environment). | **experimental** |
| v0.45.0 | **Capture-fidelity + regulated-deployment sprint** — (1) **Capture correctness fix**: `install_all()` now sets the `EventRecorder` singleton from the writer so the wire-level hooks actually write `network_events.jsonl`/`file_events.jsonl`/`human_approvals.jsonl` in real captures (previously the singleton was set only in the orchestrator's parent process, silently dropping every NetworkEvent/FileEvent in the child capture subprocess + SDK + adapter paths). Capsule manifest now references the event streams. (2) **C2PA live marking** (EU AI Act Art.50, ADR-0074 → Accepted): `nova capture --mark-provenance` writes the sealed `c2pa-manifest.json` disclosure during capture; exporter hardened to read OTel `gen_ai.*` model keys. (3) **AIBOM per-deployment automation** (EU CRA, ADR-0073): `nova aibom generate [--all] [--force]` batch-refreshes CycloneDX 1.7 AI-BOMs across a capsule store. (4) **ClickHouse schema auto-migration** on `nova serve` startup. | **experimental** |
| v0.1 | Asset Registry (SQLite, 8 CLI commands, eval-gated promotion) | **experimental** |
| v0.2 | Run Capsule MVP (`nova capture`, `nova validate`, capsule schema, OTel GenAI) | **experimental** |
| v0.3 | Replay (`forensic`, `mocked`, `semantic`, `exact`) + structural Diff | **experimental** |
| v0.4 | Trust Layer (signed Evidence Bundles, secret scanning, redaction) + Lineage graph (SQLite) + OpenLineage | **experimental** |
| v0.5 | Integrations: MCP capture, `nova mcp-proxy`, wire-level hooks (requests, httpx, plugin contract) | **experimental** |
| v0.6 | Wire-level expansion (aiohttp, urllib3, Bedrock) + full OTel GenAI semconv + Multi-target runners (Local, Docker, Kubernetes, Slurm) + `nova api-proxy` | **experimental** |
| v0.7 | Server mode (Postgres, REST API, OIDC, RBAC, offline tokens) + `nova serve --experimental` | **experimental** |
| v0.8 | Policy + Approval Gates (OPA/Rego, maker-checker) + WORM storage adapters (S3/Azure/GCS) + legal holds | **experimental** |
| v0.9 | Standard Eval Suites (GAIA, SWE-bench, AgentBench, MMLU, TruthfulQA, Smoke; OCI-pinned; Rego-gated promotion) | **experimental** |
| Phase 0 | NovaSeal v0.1 — DSSE signing, RFC 3161 timestamps, SQLite Merkle log, `nova verify` | **experimental** |
| Phase 1 | Event Envelope v1 — JSON Schema, proto3, SHA-256 pin, Pydantic model, 70 tests, 1000-event corpus CI gate | **experimental** |
| Phase 2 | Collector tier — Go binary (`novafabric-collector`), crash-safe spool (100-SIGKILL recovery tested), NovaSeal batch processor (295K events/sec, p99 4.7ms), HPC profile, cap-006 Go types. BQ-011: 4/5 acceptance criteria satisfied (Lustre hardware-gated) | **experimental** |
| Phase 3 | Parent/Child Capsule — PARENT + WORKER hierarchy, PARTIALLY_COMPLETE state, Slurm DDP support; all 4 BQ-012 acceptance criteria met (LangGraph edge types, orphan placeholder on crash, Phase 1 latency gate p99=0.26ms, `--edge-type` CLI filter) | **experimental** (BQ-012 ✅ 2026-05-17) |
| Phase 4 | Object Capsule Store — manifest chain, multi-backend router (local/S3/MinIO), WORM conformance suite (`nova-worm-test`, a separate package); put latency is not measured | **experimental** |
| Phase 5 | Metadata DB — Postgres RLS, multi-tenant isolation, PgBouncer support, `nova db migrate-to-postgres`, 85% coverage gate; `query_runs` latency is not measured | **experimental** |
| Phase 6 | Lineage at Scale — `AbstractLineageStore` ABC, KuzuDB v2 backend, benchmark harness, migration kit; cross-site federation protocol | **experimental** (KuzuDB — v2a gate cleared 2026-05-16; p99=45.5ms @ 10M edges; BQ-015 ✅); **prototype** (federation — OQ-04 sovereignty open) |
| v0.14.0 | NovaSeal linked-envelope chain maker-checker — `nova seal propose/approve/verify`, `nova policy sign`; five-check SoD verifier; JCS-bound proposal_digest; ADR-0059 | **experimental** |
| v0.14.1 | SealTab dashboard + `/api/seal/*` REST routes (GET policy, GET proposals, POST verify); `make seal-smoke-test` Makefile target | **experimental** |
| v0.14.2 | Coverage gate hardening + approval-branch tests for seal routes (2323 tests, 90% coverage) | **experimental** |
| v0.14.3 | RBAC API — role-management REST surface (`POST/DELETE/GET /v0/admin/roles`, `nova server revoke-role`, ADR-0060); BQ-011 collector: 4/5 criteria satisfied (295K events/sec, cross-language round-trip, HPC autonomy, Epilog flush; Lustre hardware-gated) | **experimental** |
| v0.14.4 | Security & CI hardening — 10 Dependabot alerts cleared (1 critical grpc, 4 high otel/devalue, 4 moderate, 1 low tmp); collector CI restored to green (Go 1.22 → 1.25, lint regex fix, race-mode latency-vs-throughput split, narrow MPL-2.0 allowlist for `hashicorp/go-version` via ADR-0024 amendment) | **experimental** |
| v0.15.0 | **BQ-012** — Parent/Child acceptance criteria: LangGraph edge-type tests, orphan-crash placeholder, p99=0.26ms commit latency gate, `--edge-type` filter on `nova lineage` blast-radius/provenance. **BQ-005** — Compliance evidence MVP: `ToolPermissionEvent` (cap-004), `PIIDetectionGate` LEGAL-HOLD DRAFT (cap-001), `AnnexIVExporter` JSON-LD (cap-002), `NIS2Exporter` Phases 1/2/3 (cap-005); `nova export-annex-iv`, `nova export-nis2`, `nova subject-proof` CLI commands; 3 new JSON Schemas. | **experimental** |
| v0.15.1 | Dashboard `ComplianceTab` (⚖ Reg) — four compliance panels: Tool Permission Events (cap-004), EU AI Act Annex IV (cap-002), NIS2 Incident Report (cap-005), GDPR Subject Proof (cap-001). Four backing API endpoints: `/api/runs/{run_id}/tool-permission-events`, `/api/compliance/annex-iv`, `/api/compliance/nis2`, `/api/compliance/subject-proof`. | **experimental** |
| v0.15.2 | Track B dashboard scale — RunsTab cursor pagination + SSE live feed (`api.searchRuns()`, `openRunStream()`, pulsing live indicator, `N of ~total` header); RegistryTab load-more pattern (append-only, `_loadPage` helper). | **experimental** |
| v0.16.0 | Governance (`nova classify`, EU AI Act/NIST/OMB risk tier, ADR-0056); Compliance audit (`nova audit`, 6 regulatory profiles); Examiner exporters (`nova export-examiner bagit/pccp/iso42001`); PBS + LSF HPC runners; LangGraph/AutoGen/CrewAI/DSPy adapters; extended capture events (File/Network/HumanApproval); Judge framework (Embedding/Numerical/LLM judges, OPA adapter, `judge_gate.rego`); NovaSeal SigningIntent enum + RFC 3161 nonce replay protection; GCS WORM complete; ADR-0061–0065. | **experimental** |
| v0.16.1 | **Track C — Live Topology Dashboard v0.1**: `nova serve --topology`; Python server-side (`serve/topology/` — ADS encoder, DeltaBuffer, ClusterStore, TopologyExtractor, Louvain + FA2 approximation); three endpoints (`GET /topology/clusters` Arrow IPC, `WS /topology/stream` TDP v1, `GET /metrics/stream` SSE); `packages/nova-dashboard/` browser SPA (React 19 + Sigma.js 3 + Graphology 0.26 + Apache Arrow 21 + FA2 Web Worker); 49 Python + 16 TypeScript tests. OQ-02/OQ-03/OQ-ADR-002 resolved. | **experimental** |
| v0.16.2 | Patch: six topology runtime deps added to `pyproject.toml`; architecture docs update; ruff cleanup. | **experimental** |
| v0.16.3 | Patch: `nova serve` bind-safety gate moved before `[serve]` import; `RunsTab` React hooks ordering fix; developer guide expanded (adapters, audit profiles, topology dev loops); release notes v0.16.0–v0.16.2. | **experimental** |
| v0.16.4 | Dashboard governance + compliance UI — `GovernanceTab` (EU AI Act / NIST / OMB risk-tier colour-coded badges); 4 new serve endpoints (`GET /api/governance/classify`, `GET /api/compliance/audit/map`, `POST /api/compliance/audit/report`, `POST /api/compliance/examiner/{format}`); extended `ComplianceTab` + `SealTab`; `commandRegistry` Governance track. | **experimental** |
| v0.16.5 | Patch: `SealTab` `inputClass` scoping crash fixed; `make bundle` / `copy-dashboard.mjs` no longer wipes `topology/`; bundle rebuilt (`DashboardApp.CNGsRY1B.js`). | **experimental** |
| v0.17.0 | **Three parallel tracks from nova-design** — (A) Evidence Fabric v1.0 core pipeline: cap-001/002/003/004/006/009 (`CapsuleEventType` enum, `CostInterceptor`, `DualObjectStore` with `NOVA_CAP003_ENABLED` flag, `CaptureLevelPolicy`, `LineageConsumer` stub, `NovaObjectStore`); `nova schema/cost/storage/erasure/policy capture-level` CLI; `[scale]` extra; **ADR-0066**. (B) **Capsule Knowledge Graph v1** — second KuzuDB instance separate from lineage; `KGStore`, `EntityNormaliser`, `GCounter`/`CRDTAccumulator`, `KGIngestionPipeline`; `nova kg init/status/ingest/query`; `[scale-kg]` extra; **ADR-0067**. (C) **TV-5 3D Topology View** (`nova serve --tv5`) — `SnapshotStore3D`, `LayoutPipeline3D` (networkx spring_layout, resolves OQ-030), TV-5 REST+WS router, `TV5Panel.tsx` Three.js component; **ADR-0068**. 157 new tests; 0 regressions on 2875-test main suite. | **experimental** |
| v0.18.0 | **Dashboard parity for v0.17.0** — DB-KG-1 (new `KGTab` + `/api/kg/status` + `/api/kg/agents/{id}/edges`); DB-CAP-1 (Capture-level panel in `PolicyTab` + `/api/policy/capture-level` GET/POST); DB-ERA-1 (GDPR erasure panel in `ComplianceTab` + `/api/compliance/erasure/request` POST + `/status` GET); DB-STG-1 (Storage operations card in `InfraTab` + `/api/storage/validate` + `/api/storage/inspect/{run_id}`). 17 new backend tests. Restores v0.11 completeness principle (every CLI capability has a dashboard equivalent). Also: Makefile `bundle` target now uses `npm run build:dashboard` so topology/ is no longer at risk of being wiped. | **experimental** |
| v0.19.0 | **Full dashboard parity + run utilities** — DB-COST-1 (`CostTab` + `/api/cost/pricing|report`); DB-SCH-1 (`SchemaTab` + `/api/schema/list`); KG init/ingest panels (`POST /api/kg/init|ingest`); Generate Run ID (`GET /api/admin/new-run-id` + `NewRunIdPanel`); Database Ops reference (`DatabaseOpsPanel`); `ValidateDistributedBlock` + parent/child API (`GET /api/runs/{id}/children`, `POST /api/runs/{id}/validate-distributed`). Tutorial sections for KG/capture-level/storage/erasure/TV-5. 26 new backend tests. **All CLI surfaces have dashboard equivalents.** | **experimental** |
| v0.19.1 | Patch: KG ingest `run_id` autocomplete; CostTab + HoldsTab `SuggestInput` wiring. | **experimental** |
| v0.19.2 | Patch: infinite API loop fix (useRef pattern on all count-reporting tabs); dagre LR edge routing (sourcePosition/targetPosition); cost price table updated (Claude 4.x + current OpenAI). | **experimental** |
| v0.20.0 | **Dashboard Tier 1 gaps** — 7 new serve endpoints + 7 new dashboard panels closing the last CLI-vs-UI gaps: `DELETE /api/assets/{n}/{v}` (unregister with status guard); `GET /api/doctor` (7-subsystem health); `POST /api/policy/test` (OPA test runner, stub-aware); `GET /api/policy/explain` (decision_id audit lookup); `GET /api/compliance/audit/coverage` (per-profile control coverage); `POST /api/compliance/audit/bundle` (ZIP export + browser download); `POST /api/compliance/audit/verify` (AuditReport schema validation). Panels added: RegistryTab delete, AdminTab diagnostics, PolicyTab test+explain, ComplianceTab coverage+bundle+verify. 91 serve tests green. | **experimental** |
| v0.22.0 | **Gap-closure sprint (nova-design audit 2026-05-19)** — closes all 7 Tier-A correctness gaps and all Tier-B partial implementations: **A-1** DeltaBuffer pub-sub (live delta push ≤1 s); **A-2** Arrow IPC binary transport for all 7 TDP delta event types; **A-3** Collector file-based dead-letter queue (`dlq.go`, `dlq_entries_total` metric); **A-4** Postgres v002 quarterly RANGE partitions (16 child tables 2024-Q1→2027-Q4); **A-5** lineage migration reads from OCS capsule zip (ADR-0022 derived-index); **A-6** `get_capsule(verify_chain=True)` walks `prev_commit_hash` chain, raises `ChainIntegrityError`; **A-7** Python NovaSeal verifier now accepts Ed25519 in addition to ECDSA P-256. **B-1** TV-5 3D completions: `LODController.tsx`, `TimeSlider.tsx`, `tv5Store.ts` (Zustand 5), msgpack browser, TTL retention, Prometheus metrics. **B-2** KG Tier 2/3: `AliasTableResolver` (asyncpg+TTL), `ReviewQueue` (SQLite), `CapsuleEventConsumer` (NATS), `GCounter`/`ORSet` WAL CRDT. **B-3** Evidence Fabric scale: ClickHouse `AggregatingMergeTree` MV (`cost_by_model_mv`), `DualObjectStore` S3 routing, `LineageConsumer` NATS JetStream pull + KuzuDB bulk COPY. 3330 tests green. | **experimental** |
| v0.23.0 | **OAS v1.0 spec track — V-0, V-1, V-2** — All 8 version-bearing JSON schemas locked to `schema_version ^1\.` (ADR-0034 §1); all 9 v1 spec docs promoted to "pre-freeze ready"; OAS umbrella doc updated with technical gate checklist. 41 new schema lock tests (8 schemas × 5 assertions + 1 migrate round-trip). `nova migrate` (V-3) already shipped in v0.22.0. 3373 tests green. Remaining gate: ≥3 design partner sign-offs (V-5, 1/3). | **experimental** |
| v0.24.0 | **B-tier feature completeness sprint** — 7 deferred implementation gaps closed: (B-5) OCS zstd dict compression (`ZstdDictRegistry`, `[ocs-compress]` extra); (B-6) maker-checker bypass notification dispatch (`BypassNotifier` protocol, File+Webhook notifiers, env-var config); (B-7) NovaSeal Cloud KMS signing (`AwsKmsSigningBackend`, `AzureKvSigningBackend`, `GcpKmsSigningBackend`, `[seal-aws/azure/gcp]` extras); (B-8) metadata DB 100K-row scale benchmark + 1% checksum assertion; (B-9) JanusGraph lineage backend with real Gremlin queries + LDBC SNB BI adaptations + Helm chart; (B-4) Python cffi spool wrapper (`NovaPySpool`) + OCB builder config; (B-10) 5 new TypeScript test files for dashboard (AdsValidator, FA2 worker, renderer, tc-001–tc-010 contracts, TDP client). 6 new optional extras. 160 dashboard TS tests; 3500+ Python tests. | **experimental** |
| v0.25.0 | **C-tier compliance documentation sprint** — research-backed audit of all C-tier compliance/standards gaps across 6 regulatory domains (GDPR, HIPAA/FDA, RFC 3161, RO-Crate/PROV-JSON, Sigstore, 10-year AI governance forecast). OQ-021 resolved: `schemas/lineage-edge.schema.json` updated to Phase 3 four-type edge vocabulary (contains/spawned/delegated_to/replayed_from). 9 new compliance ADRs (ADR-0069–0077): GDPR Art.17 crypto-shredding (design; implemented for `nova capture --pii-subject` by ADR-0314, experimental), RFC 3161 trust chain, Sigstore keyless, PQC migration, AIBOM/CycloneDX, C2PA content credentials, DID/VC identity, EU AI Act Art.12 compliance mode, multi-region log sovereignty. 12 new compliance docs (internal, not published). | **experimental** |
| v0.25.1 | **Compliance exporters + OWASP assure + Evidence Fabric** — cap-007 `nova export-ropa` (GDPR Art.30 RoPA, JSON-LD); cap-008 `nova export-aibom` (CycloneDX 1.6 AI-SBOM, no SDK); cap-009 `nova export-nist-rmf` (NIST AI RMF 1.0, GOVERN/MAP/MEASURE/MANAGE scoring, 8 metrics); `nova assure` (OWASP LLM Top 10 2025, 10 checks, E-10); `nova mcp scan` (25 OWASP rules, E-9); `novafabric.evidence_fabric` (`DuckDBAccumulator`, `EventQueueConsumer`, `LocalPIITable`); OpenSSF Scorecard CI; PgBouncer deploy config; 6-phase cluster-scale migration guide. | **experimental** |
| v0.26.0 | **Dashboard scale hardening + KG Protocol fix** — BL-1 6 SQL indexes on `SQLiteMetadataStore` (runs/assets/lineage); BL-5 TanStack Virtual scroll in `RunsTab`; BL-6 `RegistryTab` cursor-pagination; SSE `/api/events/runs`; B-2 KG Protocol type fix. | **experimental** |
| v0.26.1 | **Ecosystem adapters + doc-sync** — (E-5..E-8, ADR-0078) four framework adapters: OpenAI Agents SDK `TracingProcessor`, Google ADK `BasePlugin`, Bedrock AgentCore EventStream wrapper, A2A `ClientCallInterceptor`; executable differentiation table (E-3, `scripts/verify_differentiation_table.py`, 10 checks, D-01..D-10). Full CLI reference gap-fill: `nova run`, `nova kg alias`, `nova kg entity-queue`, `nova storage`, `nova policy capture-level`, `nova mcp risk-report`, `nova lineage-store`, `nova lineage rebuild`. Release notes, CHANGELOG, architecture docs updated. | **experimental** |
| v0.26.2 | **Lint-only patch** — remove unused `importlib.util` import from `serve/app.py`. | **experimental** |
| v0.26.3 | **G-E Track 5 dashboard parity** — `AssurancePanel` (OWASP LLM assurance, E-10) + `MCPScanPanel` (MCP supply-chain scan, E-9) + `AdaptersPanel` (adapter registry, E-5..E-8) added to `ComplianceTab`; `api.ts` `assureRun`/`mcpScan`/`listAdapters`; static bundle rebuilt; CLI ref + architecture docs updated. Every CLI surface now has a dashboard panel. | **experimental** |
| v0.26.4 | **Test isolation patch** — `asyncio.run()` in 4 test files; hardcoded worktree path fix in `test_differentiation_table.py`. | **experimental** |
| v0.26.5 | **OPA policy-source evaluation + 3 dashboard UX fixes** — `OpaEngine` now evaluates user-supplied Rego source via `policy_source`; `HomeTab` cost 401 fix; `RegistryTab` sparkline re-fetch after eval run; `MCPScanPanel` repositioned above footer. | **experimental** |
| v0.27.0 | **Full CLI-to-dashboard parity** — 11 new backend endpoints + frontend panels: seal bypass (`BypassSodPanel`), admin role assign/revoke, JWKS flush, DB upgrade, capsule migrate, validate-spec (`ValidateSpecPanel`), asset report (`ReportPanel`), MCP risk report (`MCPRiskReportPanel`), capsule delete, lineage import (`LineageImportPanel`), eval compare (`EvalComparePanel`). 59 new tests. | **experimental** |
| v0.27.1 | **Two-tier Docker stack + deploy docs** — `make dev-up` (Postgres + dashboard) and `make prod-up` (full: + ClickHouse + NATS + Kafka + PgBouncer + JanusGraph); `novafabric-` container naming; comprehensive Data layer section in the internal cluster-scale record; `NOVA_JANUSGRAPH_URL` env var. | **experimental** |
| v0.28.0 | **G-A correctness gap closure** — G-A7: `ECDSAP256Signer` in Go collector aligns with Python NovaSeal DER format (15 new tests); G-A3: `NOVA_DLQ_DIR` wired into HPC leaf spool store (DLQ struct existed since v0.22.0 but was never instantiated); G-A6: `get_capsule()` defaults to `verify_chain=True` (OQ-027). G-A1/A2/A4/A5 + G-B1/B2/B3 confirmed already closed. | **experimental** |
| v0.29.0 | **KG multi-layer topology + Policy UX + Rekor + Evidence Fabric scale tier + Compliance + v1 criteria** — `MCPServer`/`SERVED_BY` auto-discovery; `GET /api/kg/topology`; Policy Explain autocomplete; `nova export-evidence --sigstore`; `NATSJetStreamConsumer` + `ClickHouseAccumulator` + `AvroSerializer` scale backends (`NOVA_NATS_URL`/`NOVA_CLICKHOUSE_URL` env routing; `pip install novafabric[nats\|clickhouse\|avro]`) (G-B3); RFC 3161 full trust chain + CRL/OCSP revocation; `export_ro_crate()` RO-Crate v1.1 + `export_prov_json()` W3C PROV-JSON library functions (CLI shipped v0.32.0: `nova export-rocrate`, `nova lineage export-prov`) (G-C); `nova migrate-schema` batch capsule migration + pgBouncer deploy config + cluster-scale migration runbook (G-F). | **experimental** |
| v0.29.1 | **Patch** — bundle sync, `nova migrate-schema` Rich markup fix, avro test skip guard. | **experimental** |
| v0.29.2 | **KG scalability + dashboard polish** — `IngestTracker` SQLite-backed persistent ingest state (survives restarts); `query_agent_mcp_servers()` two-hop Cypher query; `nova kg status` Rich table with per-type node counts; `TopologyLayerPanel` lazy-load; `resolve_merkle_db_path()` centralised NovaSeal path logic; docs fully synced (architecture/CLI-ref/ROADMAP). | **experimental** |
| v0.29.3 | **KG ingest completeness + bug fixes** — `nova kg ingest` reads `tool-calls.jsonl` alongside `model-calls.jsonl`; `query_agent_mcp_servers()` Decimal cast fix; `NOVAFABRIC_SEAL_DB_PATH` env-var now beats `novaseal.yaml`; dashboard `AgentQueryPanel` shows MCP servers table; `GET /api/kg/agents/{id}/edges` includes `mcp_servers`; `docs/developer-guide.md` MCPServer extension section. | **experimental** |
| v0.29.4 | **Dashboard `AgentQueryPanel` MCP servers table** — `GET /api/kg/agents/{id}/edges` includes `mcp_servers` 2-hop list; `AgentQueryPanel` renders third results table; lineage.md KG section fully synced (env-var table, `IngestTracker`, API surface). | **experimental** |
| v0.30.0 | **Dashboard CLI parity: `nova verify`, `nova suggest-register`, `nova lineage emit-openlineage` panels** — `CapsuleVerifyPanel` (SealTab), `SuggestRegisterPanel` (RegistryTab), `OpenLineageExportPanel` (LineageTab); `POST /api/runs/{id}/verify`; `GET /api/lineage/{id}/emit-openlineage`; `POST /api/assets/register-from-yaml`; bug fixes (TraceDiffGraph span matching, SealTab empty-log UX); `default_capsule_dir()` single-source-of-truth fix. | **experimental** |
| v0.30.3 | **Icon fix + UX improvements + Reports tab + SuggestInput 100% coverage** — Favicon N-path corrected (was M); hex frame + apple-touch-icon; brand mark in collapsed sidebar; collapsible sidebar groups (localStorage); breadcrumb top bar with connection pill; TABS order synced from NAV_GROUPS; dynamic keyboard help; EmptyState icon prop (padding p-12→p-8); badge colour fix (neutral/info-blue). New `ReportsTab` Catalog+Builder layout with 10 report types (Developer/Ops/Compliance/Management); 10 `/api/reports/*` endpoints; CSV+JSON+PDF export; `api.reports.fetch()`; 13 new tests; JSONL TraceSpanView in CapsuleInspector. `SuggestInput` now covers all 6 remaining bare ID inputs: `deploymentId`/`incidentId` (localStorage MRU), `subjectId` panels (localStorage MRU), `runId` in AssurancePanel + StorageOpsCard (live-fetched). `useLocalMru` hook. 3827 tests. | **experimental** |
| v0.44.0 | **6-track compliance + cryptography sprint** — OQ-01 resolved: `nova pii erase` GDPR Art.17 DEK lifecycle (DEKStore, ErasureReceipt, AES-256-GCM, ADR-0069 Accepted; write-time encryption added later for `nova capture --pii-subject`, ADR-0314, experimental); cap-001 graduates to active; `NOVA_CAP003_ENABLED` defaults true. RFC 3161 trust chain: `NonceStore` (63-bit nonce replay guard, offline_mode), `verify_tsa_cert_chain()` cert-chain depth ≤4 (ADR-0070 Accepted). Sigstore keyless: `nova seal sign --backend sigstore`, `nova verify --backend sigstore`, Sigstore Bundle v0.3, `novafabric[sigstore]` extra (ADR-0071 Accepted). `nova export-hipaa-proof` — all 18 Safe Harbor identifier categories, proof_digest. Postgres partition benchmark on a lab server (24 vCPU / 62 GiB / PG 16.13): 10K×1M rows, p99 worst-case 16 ms (12× below FR-17 gate). pgBouncer citation gap resolved (ADR-0050/0052). 143 new tests. **Dashboard parity restored**: `PiiErasePanel` (ComplianceTab), `HIPAAProofPanel` (ComplianceTab), `SigstoreSignPanel` (SealTab), `SigstoreVerifyPanel` (SealTab) — all 20 dashboard tabs have complete CLI parity with v0.44.0. 10 new serve tests. | **experimental** |
| v0.43.0 | **CLI help overhaul** — all ~55 `nova` commands now have a `Scope:` line and `\b Examples:` block; 8 `str` Enum types (`RunnerName`, `ReplayMode`, `DiffOutputFormat`, `ReportFormat`, `LineageOutputFormat`, `AssureOutputFormat`, `ScanSeverity`, `ScanThreshold`) give shell tab-completion and typed validation; ADR refs removed from all user-facing help strings. | **stable** |
| v0.42.0 | **KG bulk ingest** — `nova kg ingest --all` + `--capsule-dir`; `POST /api/kg/ingest-all`; **Re-ingest All** dashboard button in KG tab. Scans all capsule subdirectories, tracks already-ingested dirs via `IngestTracker`, displays per-capsule progress. | **stable** |
| v0.41.0 | **Test coverage sprint** — 36 new tests across `cli/test_approve_cmd.py`, `cli/test_rebuild_cmd.py`, `cli/test_storage_scale_cmd.py`, `lineage/test_federation_shard_local.py` (token branch coverage), `trust/test_rfc3161.py` (chain-verification paths, DER long-form, OCSP/CRL URL extraction). 4114 tests total. | **stable** |
| v0.40.0 | **CLI gap closure: `nova eval list` + `nova policy list`** — `nova eval list` discovers all `novafabric.eval_suites` entry-point adapters and shows suite ID, version, OCI digest, and module path; `nova policy list` shows Rego bundle files + signed `PolicyStore` versions with `--namespace` filter; `PolicyStore.list_all()`; 11 new tests. | **stable** |
| v0.39.0 | **CycloneDX ML-BOM upgrade 1.6 → 1.7** — `AIBOMExporter` emits `specVersion: "1.7"` (ECMA-424 2nd Edition); `metadata.tools` object format; `metadata.lifecycles`; `modelCard.limitations` (CRA Art.9 disclosure); `type: "data"` dataset components from `lineage_datasets`; dynamic tool version. 7 new tests; 26 total. | **experimental** |
| v0.38.1 | **`nova init` — pip install first-run setup** — creates `NOVAFABRIC_HOME` directory structure (`capsules/`, `keys/`, `replays/`); generates Ed25519 signing keypair (mode 600); idempotent (`--force` to regenerate). 17 tests. | **stable** |
| v0.38.0 | **Scale-S4: Postgres Merkle log for NovaSeal** — `PostgresMerkleLog` (psycopg3); `open_merkle_log()` URI-dispatch factory; sampled `verify_consistency()` (entry re-hash only; the root pass stays O(N), ~1.9 s at 1M entries — the 200 ms criterion was never met and is **withdrawn**, ADR-0268); `--full` audit flag; `[seal-postgres]` extras; `NOVAFABRIC_SEAL_DB_PATH` DSN support; CLI default DB honored at invocation time. | **experimental** |
| v0.37.0 | **Dashboard parity for compliance CLIs** — `ComplianceTab` gains 4 panels: GDPR Art.30 RoPA Export, AI-SBOM Export (CycloneDX 1.6), NIST AI RMF Report (GOVERN/MAP/MEASURE/MANAGE scores), AIBOM Coverage Status (CRA); 4 new `nova serve` endpoints; 8 new integration tests. | **experimental** |
| v0.36.0 | **Scale-S3: CapsuleWatcher + `nova ingest-capsule`** — background capsule indexer with `PollingBackend` (default) and `WatchdogBackend` (inotify/FSEvents/kqueue); `nova ingest-capsule` CLI (single / `--all` / `--watch`); `[watch]` extras (`watchdog>=4.0.0`); `NOVA_WATCHER_BACKEND` + `NOVA_WATCHER_INTERVAL` env vars; `nova serve` delegates startup and incremental indexing to `CapsuleWatcher`; `watchdog` in dev deps for full CI coverage; 29 tests. | **experimental** |
| v0.35.0 | **AIBOM / CRA compliance** — `nova aibom status` (CRA SBOM coverage tracker); `nova export-aibom --output` default to `<capsule_dir>/aibom.json`; ADR-0073 Accepted; 19 AIBOM tests. Security: sqlfluff 4.2.1, idna 3.15, ws 8.20.1. | **experimental** |
| v0.34.0 | **Dashboard parity for v0.32–v0.33 regulatory CLIs** — `RoCrateExportPanel` + `C2paExportPanel` (ComplianceTab), `ProvJsonExportPanel` (LineageTab), `EuAiActStatusPanel` + `EuAiActExportPanel` (GovernanceTab); 5 new REST endpoints; 22 new tests. | **experimental** |
| v0.33.0 | **Regulatory compliance exporters (EU AI Act Art.50 + Art.12)** — `nova export-c2pa` (C2PA v2.3 manifest, `c2pa.ai.generated: true`, TSP-signing-ready, ADR-0074); `nova euaiact export` (Art.12 log events, date-range filter, Art.74 authority access, ADR-0076); `nova euaiact status`; `is_within_retention()` for GDPR Art.17(3)(b) deferral gate. 35 new tests. | **experimental** |
| v0.32.0 | **Compliance CLI wiring** — `nova export-rocrate <capsule_dir>` (RO-Crate v1.1 ZIP; library shipped v0.29.0, CLI wired v0.32.0); `nova lineage export-prov <capsule_dir>` (W3C PROV-JSON; library shipped v0.29.0, CLI wired v0.32.0). 19 new tests. | **experimental** |
| v0.31.1 | **KGStore Prometheus metrics** — optional `prometheus_client` instrumentation; 4 counters/gauges (`novafabric_kg_node_merge_total`, `_edge_upsert_total`, `_crdt_merge_total`, `_node_count`); graceful fallback when library absent. | **experimental** |
| v0.31.0 | **Dashboard CLI parity sprint — 7 gaps closed** — KGQueryPanel (`nova kg query`), KGAuditPanel (`nova kg audit`), EntityQueuePanel (`nova kg entity-queue list/approve/reject/stats`), KGAliasPanel (`nova kg alias list/register`); GdprErasurePanel erasure-status section (`nova erasure status`); AuditMapPanel (`nova audit map --profile`); RunsTab Children view (`nova run show --with-children`). 2 new backend endpoints (GET/POST `/api/kg/aliases`); 8 new `api.ts` methods; 9 new backend tests. 3837 tests. | **experimental** |

---

## Shipped — Top-10 must-have campaign (2026-07-24, ADRs 0202–0211, all experimental first slices)

Selected by a three-agent evidence sweep (documented backlog · code-level stubs ·
operational must-haves) as the ten most important missing-or-weak capabilities.
Each = proposed ADR + v0 spec + tested vertical slice (P1); later phases stay
planned/future design per each ADR.

| # | ADR | Capability | P1 shipped |
|---|-----|-----------|------------|
| F1 | 0202 | Python client SDK (`novafabric.client`) | sync httpx client: auth, upload, pagination, scores, retries |
| F2 | 0203 | Server ingest hardening | size cap 413, streaming spool, zip guards, zip-slip + wedge fixes |
| F3 | 0204 | Capsule content search | FTS5 post-redaction index, `nova search`, `scope=content` |
| F4 | 0205 | Webhook subscription registry | `/v0/webhooks` CRUD + signed deliveries + delivery log |
| F5 | 0206 | Keyset pagination + capsule deletion | v1 seek cursors, DELETE + bulk-delete, hold/WORM refusal |
| F6 | 0207 | Verified batch import (`nova import`) | fail-closed manifest/hash verification, staged unpack, receipts |
| F7 | 0208 | Usage metering + workspace quotas | usage ledger, `GET /v0/usage`, per-workspace budgets · **P2 experimental (2026-09-24, v0.102.0): `nova server usage reconcile` + `export`** |
| F8 | 0209 | Extended-event capture wiring | `capture.record` façade, adapter wirings, redaction-hole closure |
| F9 | 0210 | Real REST erasure execution | persisted queue → real DEK shred, receipts, fail-closed states |
| F10 | 0211 | pg restore + schema-skew guard | automated pg_restore path, fail-closed startup guard, `db upgrade --track` |

Deliberately excluded (gated): lineage at-scale backends (live AGE + benchmark),
HA multi-replica (needs its own ADR + infra), SAML ACS / OAS-freeze / SCIM-live
(license/partner), `pending_parent_timeout` REC-2 (needs BDFL value decision).

## Shipped — v0.27.x (Compliance Implementation Sprint) — corrected 2026-07-30, this section was mislabeled "Planned" though every row below shipped v0.32.0–v0.45.0

Goal: implement the compliance ADRs written in v0.25.0. All nine items shipped between v0.32.0 and v0.45.0; only two sub-parts remain deferred (C2PA TSP hard-binding signature, Art.12 capture-time gate), noted inline below.

| Feature | ADR | Deadline driver |
|---|---|---|
| ~~GDPR Art.17 DEK lifecycle — `nova pii erase` + `nova pii status`; DEKStore; ErasureReceipt; cap-001 graduates from LEGAL-HOLD DRAFT~~ — **shipped v0.44.0 without write-time encryption**; write-time encryption (ADR-0069 §2) lands with ADR-0314 for `nova capture --pii-subject` (experimental) | ADR-0069 Accepted | GDPR Art.17 (existing obligation) |
| ~~RFC 3161 trust chain + nonce replay guard — air-gapped TSA verification; offline_mode for HPC; cert-chain depth ≤4~~ — **shipped v0.44.0** | ADR-0070 Accepted | eIDAS / QTSP trust chain |
| RO-Crate v1.1 FAIR export — `nova export-rocrate`; machine-readable research object metadata | — | FAIR data mandates | **shipped v0.32.0** |
| W3C PROV-JSON lineage export — `nova lineage export-prov`; standard provenance graph for interoperability | — | OpenLineage / W3C PROV | **shipped v0.32.0** |
| ~~HIPAA Safe Harbor cryptographic proof — `nova export-hipaa-proof`; 18-identifier de-identification~~ — **shipped v0.44.0** | — | HIPAA Safe Harbor §164.514(b) |
| ~~AIBOM upgrade CycloneDX 1.6 → 1.7~~ — **shipped v0.39.0** — `nova export-aibom` emits CycloneDX 1.7 (ECMA-424 2nd Edition); `metadata.tools` object format, `metadata.lifecycles`, `modelCard.limitations`, `type: "data"` dataset components; ADR-0073 Accepted | ADR-0073 | EU CRA SBOM duties apply 2027-12-11 |
| C2PA content credentials — `nova export-c2pa` (post-hoc) + `nova capture --mark-provenance` (live, sealed) | ADR-0074 **Accepted** | EU AI Act Art.50 deadline 2026-08-02 | **shipped** — export v0.33.0, live in-capture marking v0.45.0; TSP hard-binding signature deferred |
| ~~Sigstore keyless signing — `nova seal sign --backend sigstore`; Sigstore Bundle v0.3; `novafabric[sigstore]` extra~~ — **shipped v0.44.0** (Fulcio OIDC + Rekor v2; `nova verify --backend sigstore`; full CRL/OCSP deferred to future) | ADR-0071 Accepted | ADR-0055 Sigstore path |
| EU AI Act Art.12 compliance mode — `nova euaiact export` | ADR-0076 | EU AI Act Art.12 applies to Annex III systems from 2027-12-02 (Regulation (EU) 2026/1744) | **shipped v0.33.0** (authority export; capture-time gate deferred) |

---

## Regulatory Deadline Calendar

Dates represent mandatory or significant regulatory milestones relevant to NovaFabric deployments. All items are documented as **planned** or **future design** — NovaFabric does not certify compliance.

| Date | Regulation / Standard | Obligation | ADR |
|---|---|---|---|
| **2026-08-02** | EU AI Act Art.50 | C2PA content marking mandatory for AI-generated content; `nova export-c2pa` (post-hoc) + `nova capture --mark-provenance` (live, sealed) ✅ shipped v0.45.0 | ADR-0074 |
| **2027-12-11** | EU Cyber Resilience Act (CRA) | SBOM duties apply (reporting duties from 2026-09-11); `nova export-aibom` + `nova aibom generate --all` (per-deployment automation) ✅ shipped v0.45.0 | ADR-0073 |
| **2027-12-02** | EU AI Act Art.12 | High-risk AI logging requirements apply to Annex III systems, as amended by Regulation (EU) 2026/1744 (Digital Omnibus on AI, OJ 24 July 2026; it replaced 2026-08-02); check the Official Journal; `nova euaiact export` supports authority access to logs (Art. 21(2)) | ADR-0076 |
| **2027-12-11** | EU CRA | Full CRA application; all products with digital elements in scope | ADR-0073 |
| **2028-08-02** | EU AI Act Art.12 | Extended application to AI in regulated products (medical devices, machinery, vehicles) | ADR-0076 |
| **2029** | PQC migration window opens | 10-year retained artifacts signed with ECDSA today must be re-signed or co-signed with ML-DSA before ECDSA deprecation | ADR-0072 |
| **2030** | NIST IR 8547 | RSA and ECDSA deprecated for US federal systems; NovaSeal must offer ML-DSA as primary signing algorithm | ADR-0072 |
| **2031–2033** | EU binding DID/VC agent identity | EU digital identity framework expected to mandate verifiable credentials for autonomous AI agents | ADR-0075 |
| **2035** | NIST IR 8547 | RSA and ECDSA disallowed entirely for US federal systems; ECDSA-only capsule chains unverifiable | ADR-0072 |

---

## In progress — v1.0 (OAS spec stability)

| Track | Feature | Status |
|---|---|---|
| V-0 | ADR-0034 + OAS v1.0 umbrella spec | ✅ **complete** (v0.23.0) |
| V-1 | OAS extensions registry + 9 spec doc promotions | ✅ **complete** (v0.23.0) |
| V-2 | Schema promotions (8 schemas locked to `^1\.`) | ✅ **complete** (v0.23.0) |
| V-3 | `nova migrate` CLI — v0.1.x → v1.0.0 capsule conversion | ✅ **complete** (v0.22.0, 51 tests) |
| V-4 | LF AI & Data Sandbox application draft | **experimental** (submit when sponsor identified) |
| V-5 | Design partner recruitment (≥ 3 **independent** sign-offs for `Adopted` status) | **blocked — 0/3 independent**. The register holds one entry, the BDFL's own self-validation, which ADR-0034 explicitly excludes from the independence requirement; the register states "zero independent sign-offs have been recorded". Not an engineering task — cannot be unblocked by code (ADR-0223 §Context). |

---

## Cluster-scale phases — all shipped

Cluster-scale Phases 0–5 (NovaSeal, Event Envelope, Collector, Parent/Child, Object
Capsule Store, Metadata Store + RLS) are shipped; per-phase maturity labels are in the
Shipped table above. Research documentation is kept in the maintainers' internal design record, not in this public repository.

**Phase 6 (Lineage at scale) is shipped.** The default `SqliteLineageStore` works
today, the DuckDB multi-hop summary tier ships (v0.60), and — corrected 2026-07-29;
this section previously read "at-scale graph backends remain planned," which was
stale — **all four at-scale graph backends are implemented and
testcontainers-verified** (v0.68.0–v0.70.0):

| Backend | File | Status |
|---|---|---|
| `SqliteLineageStore` | `lineage/store.py` | ✅ works today (default) |
| KuzuDB | `lineage/backends/kuzu.py` | ✅ works today — 10M-edge p99 benchmark cleared (ADR-0053, 45.5ms blast_radius, 10.98× under the 500ms gate) |
| Postgres | `lineage/backends/postgres.py` | ✅ works today — recursive-CTE, testcontainers-parity-tested vs SQLite (v0.68.0), no AGE extension required |
| Apache AGE | `lineage/backends/age.py` | ✅ works today — openCypher, testcontainers-verified (v0.69.0) |
| JanusGraph | `lineage/backends/janusgraph.py` | ✅ works today — Gremlin/GraphSON, live-verified (v0.70.0) |

Zero `NotImplementedError` stubs remain across the four backends. Broad federation
and a v1.0 schema freeze remain forward-looking design intent.

(Note: Scale-S4's shipped `PostgresMerkleLog` is the NovaSeal *transparency-log* backend,
a different subsystem from these lineage *graph* backends.)

---

## Shipped — v0.11 Dashboard Completeness

Goal: every CLI capability has a dashboard equivalent.

| Track | Feature | Status |
|---|---|---|
| ~~DC-1~~ | Evidence verification UI — inline `sig/tsr/log` badges (Ed25519 DSSE + RFC 3161 + NovaSeal Merkle) | **experimental** (2026-05-14) |
| ~~DC-2~~ | Legal holds tab — place / release / list holds; sidebar count badge | **experimental** (2026-05-14) |
| ~~DC-3~~ | Secrets viewer — redaction proof panel in RunsTab | **experimental** (2026-05-14) |
| ~~DC-4~~ | Semantic + exact replay UI — similarity gauge + determinism eligibility card | **experimental** (2026-05-14) |
| ~~DC-5~~ | Policy check UI — PolicyTab with OPA/Rego policy tester, ALLOW/DENY badge | **experimental** (2026-05-14); OPA explain trace viewer added v0.13.2 |
| ~~DC-6~~ | Asset spec diff — Compare… modal + diff table in Registry tab | **experimental** (2026-05-14) |
| ~~DC-7~~ | Capsule validation UI — Validate button + expandable error badge in RunsTab | **experimental** (2026-05-14) |
| ~~DC-8~~ | Diff URL persistence — `?run_a=&run_b=` (v0.11) → migrated to `?run_ids=…` in v0.13.3 | **experimental** (2026-05-13; format updated 2026-05-15) |

---

## Shipped — v0.12 Asset Intelligence

Goal: close all six asset lifecycle gaps; add dashboard compare shortcut.

| Track | Feature | Status |
|---|---|---|
| ~~AI-2~~ | `nova asset diff agent@v1 agent@v2` — spec-level diff (unified + JSON output) | **experimental** (v0.11.1, 2026-05-14) |
| ~~AI-3~~ | `nova rollback my-agent` — atomic archive + restore of previous production version | **experimental** (v0.12.0, 2026-05-14) |
| ~~AI-4~~ | `nova list --stale [--stale-days N]` — surface assets inactive > N days | **experimental** (v0.12.0, 2026-05-14) |
| ~~AI-5~~ | Asset status at consumption — `status_at_consumption` written to `assets.jsonl` + lineage | **experimental** (v0.11.1, 2026-05-14) |
| ~~AI-6~~ | Declared dependency graph — `depends_on` edges written at `nova register` time | **experimental** (v0.11.1, 2026-05-14) |
| ~~C-4~~ | RunsTab multi-select → DiffTab compare shortcut — check 2 rows, "Compare selected ⊕" auto-jumps | **experimental** (v0.12.0, 2026-05-14) |
| ~~C-5~~ | `--require-asset-status` gate on `nova capture` — pre-capture status enforcement | **experimental** (v0.12.0, 2026-05-14) |
| ~~C-2 / AI-1~~ | `nova suggest-register` — asset suggestion engine; analyze capsules, draft YAMLs, 3 modes (interactive / draft-only / auto); dashboard smart empty state; post-capture hint | **experimental** (v0.12.1, 2026-05-14) |
| ~~AI-7~~ | `nova unregister <name@version>` — hard-delete with status guard + audit trail | **experimental** (v0.12.6, 2026-05-14) |
| ~~UX-2~~ | Dashboard coverage Phase 1 — 35-command Commands tab (4 journey tracks), Lineage QueryPanel, InfraTab (10 Phase 0–6 component cards), enriched CaptureTab | **experimental** (v0.12.7, 2026-05-14) |
| ~~UX-1~~ | Dashboard autocomplete suggestions — `SuggestInput` shared component; context-aware ref inputs across all tabs (Lineage, Diff, Holds, Policy, Compliance, Infra — 100% coverage v0.30.3); `useLocalMru` for free-text fields | **experimental** (v0.12.7→v0.30.3, 2026-05-20) |
| ~~EU-1/EU-2~~ | Eval results panel: null score → `—`, empty suite name → `(unknown suite)` | **experimental** (v0.12.8, 2026-05-14) |
| ~~Bug-1~~ | Promote dialog: invalid target statuses disabled (`archived → production` was wrongly allowed) | **experimental** (v0.12.9, 2026-05-14) |
| ~~Bug-2~~ | Promote dialog: inline error banner on 4xx responses (was toast-only, dialog stayed open) | **experimental** (v0.12.9, 2026-05-14) |
| ~~Bug-3~~ | Promote dialog: eval-gate copy now conditional on `asset_type === 'agent'` | **experimental** (v0.12.9, 2026-05-14) |

---

## Shipped — v0.12.x Dashboard UX Improvements

Goal: polish the 13-tab dashboard based on a full stress-test walkthrough.

| Track | Feature | Status |
|---|---|---|
| ~~DU-1~~ | Status filter pill-bar above RunsTab table (All / running / success / failure / error) | **experimental** (a612186, 2026-05-14) |
| ~~DU-2~~ | Copy-to-clipboard icon on run ID cells in RunsTab (hover-reveal) | **experimental** (a612186, 2026-05-14) |
| ~~DU-3~~ | Ancestry breadcrumb above selected node in LineageTab detail panel | **experimental** (76254b0, 2026-05-14) |
| ~~DU-4~~ | Persist last diff comparison (from/to/result) in `sessionStorage` across navigation | **experimental** (d8c2805, 2026-05-14) |
| ~~DU-5~~ | Bulk promote — checkbox column + floating action bar for batch promotion | **experimental** (8f233a5, 2026-05-14) |
| ~~DU-6~~ | Action-type filter dropdown on AuditTab (promote / eval / rollback / approve / register) | **experimental** (0cebd5d, 2026-05-14) |
| ~~DU-7~~ | Staleness indicator — amber border on HomeTab resume cards older than 24 h | **experimental** (0cebd5d, 2026-05-14) |
| ~~DU-8~~ | "Open folder" link in CaptureTab recent capsules when local path is present | **experimental** (4513cdd, 2026-05-14) |
| ~~DU-9~~ | Client-side Rego syntax feedback in PolicyTab textarea (missing `package`, unbalanced `{}`) | **experimental** (4513cdd, 2026-05-14) |
| ~~DU-10~~ | Shared `<EmptyState>` component — `bordered`/`fill`/`inline` variants; applied to HoldsTab, AuditTab, RunsTab, EvidenceList, RegistryBrowser, LineageGraph | **experimental** (v0.13.1, 2026-05-15) |
| ~~Hooks-1~~ | AuditTab blank page — `useMemo(availableActions)` moved before early returns; `(entries ?? [])` null guard | **experimental** (v0.12.10, 2026-05-14) |
| ~~Hooks-2~~ | LineageTab blank page — `useMemo(ancestors)` moved before early returns; rewrote to depend only on `selectedNode` + `edges` | **experimental** (v0.12.10, 2026-05-14) |
| ~~Paths-1~~ | `NOVAFABRIC_HOME` — single canonical data root; all internal paths derive from it (`registry.db`, `.serve-token`, `dashboard-audit.jsonl`); Docker container sets `NOVAFABRIC_HOME=/data/nova` | **experimental** (v0.12.11, 2026-05-14) |
| ~~Cap-6~~ | Lineage injection guard — `POST /capsules/upload` rejects children with a non-existent `parent_run_id` within the 24-hour orphan window; error code `parent_not_found` | **experimental** (v0.12.12, 2026-05-15) |
| ~~Cap-7~~ | Cyclic lineage detection — `CapsuleTreeAssembler` raises `CyclicLineageError` on A→B→A cycles instead of `RecursionError` | **experimental** (v0.12.12, 2026-05-15) |
| ~~Obs-1~~ | Orphan Prometheus counter — `novafabric_orphan_created_total{reason}` optional counter in `OrphanManager`; degrades silently if `prometheus_client` absent | **experimental** (v0.12.12, 2026-05-15) |
| ~~Sec-T1~~ | Security regression suite — 4 tests for Cap-6 (lineage injection), Cap-7 (cycle detection), and ADR-0045 fail-open window semantics; `pyproject.toml` version realigned | **experimental** (v0.12.13, 2026-05-15) |
| ~~Bundle-1~~ | Rebuild `src/novafabric/serve/static/` from v0.12.14 source — fixes lineage node click not updating detail panel in `nova serve`; hooks fix (v0.12.10) was in source but stale bundle still shipped | **experimental** (v0.12.14, 2026-05-15) |
| ~~Seal-1~~ | TSA signature verification — `verify_timestamp()` now validates CMS `SignerInfo.signature` against the embedded TSA certificate; degrade-safe (falls back to hash-only when CMS structure absent or unsupported) | **experimental** (v0.12.15, 2026-05-15) |
| ~~Seal-2~~ | `NovaSeal.seal()` p99 CI gate — 100-round `pytest-benchmark` harness asserts p99 < 200 ms; dedicated `seal-latency-gate` CI job with JSON artifact; `--benchmark-disable` on coverage step | **experimental** (v0.12.16, 2026-05-15) |

---

## Shipped — v0.13 Trust, Approval, and Multi-Run Diff

| Track | Feature | Status |
|---|---|---|
| ~~D-5 / ADR-0058~~ | Maker-checker dual-approval — `nova promote propose/approve`; Ed25519 keypair auto-generated per identity; SoD enforced at crypto level; opt-in `maker_checker_gate.rego`; ADR-0018 amended | **experimental** (v0.13.0, 2026-05-15) |
| ~~DU-10~~ | Shared `<EmptyState>` component — `bordered`/`fill`/`inline` variants; replaces 8 ad-hoc empty states across the dashboard | **experimental** (v0.13.1, 2026-05-15) |
| ~~DC-5 Explain~~ | OPA trace viewer in PolicyTab — "explain" checkbox fires `--explain full --format pretty`; `trace_text` in `PolicyDecision`; collapsible trace panel (max 256 px) in the decision result | **experimental** (v0.13.2, 2026-05-15) |
| ~~C-5 / N-run Diff~~ | N-run diff in dashboard — RunsTab checkbox cap 2→5; DiffTab baseline + N-1 parallel diffs via `runMultiDiff`; stacked collapsible `MultiDiffCard` panels; URL `?run_ids=a,b,c` | **experimental** (v0.13.3, 2026-05-15) |
| ~~LG-dbl~~ | LineageGraph double-click selects node instead of zooming (`zoomOnDoubleClick=false`); test coverage restored to 90% (OpaEngine trace + serve infra/admin tests) | **experimental** (v0.13.4, 2026-05-15) |
| ~~BQ-016~~ | Parent/child capsule security hardening — `POST /v0/capsules` rejects child with non-existent `parent_run_id` (HTTP 409); `CyclicLineageError` on A→B→A; `novafabric_orphan_created_total` counter; all items confirmed pre-existing | **experimental** (confirmed v0.13.5, 2026-05-15) |
| ~~BQ-017a~~ | Envelope version pre-filter in Go collector — `filterInvalidEnvelopeVersions()` drops records with `envelope_version != "1"` before signing; `nova_invalid_envelope_version_total{observed_version}` counter; 8 new Go processor tests | **experimental** (v0.13.5, 2026-05-15) |
| ~~BQ-017b~~ | `ObjectCapsuleStore.get_capsule()` — reads SHA-256 pin from manifest chain, verifies bytes from WORM backend, raises `CapsuleIntegrityError` on mismatch; 3 protocol tests | **experimental** (v0.13.5, 2026-05-15) |
| ~~BQ-017c~~ | `tests/envelope/test_backwards_compat.py` — 7 contract tests: forward-compat (unknown fields tolerated) + version gating (`envelope_version != "1"` rejected) | **experimental** (v0.13.5, 2026-05-15) |

---

## Shipped — Regulated-Industries ADR Formalizations

Goal: formalize the seven regulated-industries design decisions from an internal SoA2Prod study (not published) as first-class ADRs in the main series. Status `Proposed` = design frozen,
code not yet implemented unless noted.

| ADR | Title | Status |
|---|---|---|
| ADR-0054 | DSSE Signing Envelope — PAE encoding, ECDSA P-256/SHA-256, `.seal/` layout | **Proposed** (x509 path ships as **experimental** in NovaSeal v0.12; 2026-05-14) |
| ADR-0055 | Dual-Mode Signing Identity — `profile: sigstore` (Fulcio+Rekor) vs `profile: x509` (PKCS#11 HSM / PKCS#12) | **experimental** — both modes shipped (`nova seal sign --backend sigstore`, Cloud KMS backends); PKCS#11 real-HSM verification still infra-gated (2026-07-15 audit) · **CA-bundle chain validation experimental** (2026-09-24, v0.102.0: `nova verify --ca-bundle`) |
| ADR-0056 | Rules-Based Risk-Tier Classifier — deterministic YAML vocabularies, EU AI Act / NIST RMF / OMB M-24-10 tiers | **works today** — shipped v0.16.0 (`nova classify`, `src/novafabric/governance/`; label was stale, corrected 2026-07-15) |
| ADR-0057 | Per-Tenant Merkle Log — Trillian-compatible append-only log (SQLite dev / Postgres prod); RFC 6962 tree; signed leaf entries | **experimental** — SQLite + `PostgresMerkleLog` (`seal-postgres` extra) both shipped, consistency proofs via `--consistency` (v0.50.0; label corrected 2026-07-15) |
| ~~ADR-0058~~ | Maker-Checker Dual-Approval for `nova promote` — `propose`/`approve` sub-commands, Ed25519 keyring, SoD at crypto level, opt-in Rego gate | **experimental** (v0.13.0, 2026-05-15) |

ADR-004 (WormAdapter) and ADR-007 (RFC 3161) were already formalized as ADR-0031 and
ADR-0030 respectively; ADR-001 as ADR-0054.

---

## Shipped — Dashboard UI Completeness Phase 2 (label corrected 2026-07-15)

> **All eight DD tracks below shipped** across v0.27.0–v0.48.0 (verified against
> `serve/app.py` + the served `api.ts` bundle: rollback endpoint, approvals,
> collector status, `doctor` health card, lineage time-travel, manifest-chain
> browser, admin tokens/roles). This section had been left labeled "Planned".

Goal: every shipped CLI capability and cluster-scale component has a dashboard UI or
a clear, interactive placeholder with CLI guidance. Phase 1 shipped 2026-05-14
(13→35 commands, Lineage query panel, InfraTab, enriched CaptureTab).

| Track | Feature | Needs |
|---|---|---|
| DD-1 | Parent/child hierarchy tree in Runs tab — `nova run show --with-children` UI; PARENT + WORKER tree, PARTIALLY_COMPLETE badge | New tree-view component; no new API needed (`/api/runs/{id}` already returns parent/child fields) |
| DD-2 | Collector status card in Infra tab — live `nova_*` Prometheus metric scrape; spool lag, signing p99, event/sec gauge | New `/api/infra/collector` endpoint in serve; Prometheus pull from collector sidecar |
| DD-3 | Rollback button in Registry tab — one-click `nova rollback` from asset detail panel; confirm dialog + audit log entry | New `POST /api/assets/{name}/rollback` endpoint; mirrors existing promote route |
| DD-4 | Approval workflow in Registry tab — pending approvals list, role-tagged approve button, approval count badge on promote gate | New `GET /api/assets/{id}/approvals` + `POST /api/assets/{id}/approve` endpoints |
| DD-5 | `nova doctor` health card in Home tab — backend type, key store, OPA binary, schema version shown on connect | Extend `/api/health` to return storage type, key path, OPA availability |
| DD-6 | Lineage time-travel query in Lineage tab — `at` timestamp picker extends QueryPanel; uses existing `nova lineage time-travel` logic | New `GET /api/lineage/time-travel/{ref}?at=` endpoint in serve |
| DD-7 | Object Store browser in Infra tab — manifest chain list, chunk stats, WORM conformance score | New `GET /api/storage/manifest-chain` endpoint; requires Object Capsule Store wired into serve |
| DD-8 | Server admin panel — issue/revoke tokens, assign RBAC roles from dashboard (server mode only) | New `POST /api/admin/tokens`, `POST /api/admin/roles` endpoints; gated on `NOVA_SERVER_MODE=true` |

---

## Partially shipped — v0.13 Live Dashboard + Scale (labels corrected 2026-07-15)

> **SC-1 (SSE live feed), SC-2 (virtualized tables), SC-3 (default time-window on
> `/api/runs`) shipped** (v0.26.0 BL-6 SSE stream, v0.48.0 virtualized DataTable,
> `searchRuns` `since`/`until`). **SC-4/SC-5/SC-6 remain `planned`.**

Goal: dashboard works correctly under sustained write load and shows live experiment
progress. **All items need state-of-the-art engineering research before implementation.**

| Track | Feature | Research needed |
|---|---|---|
| SC-1 | SSE / WebSocket live feed — replace 5-second polling for run status transitions | FastAPI SSE patterns, event schema design, client reconnect strategy |
| SC-2 | Virtual scrolling for RunsTab — handle 100K+ rows without DOM collapse | TanStack Virtual vs AG Grid Community (both MIT); windowing strategy |
| SC-3 | Default time-window on `/api/runs` — no unbounded queries | Index strategy, UI date-range picker |
| SC-4 | Node/rack topology filter — filter by hostname, SLURM job ID, K8s node | Requires SC-3 index work first. Capsules carry `host.slurm.job_id` since ADR-0307 (v0.105.0); hostnames and K8s nodes are still not recorded |
| SC-5 | Pre-aggregated Home tab counts — `COUNT(*)` at 1B rows needs materialized views | Postgres materialized view refresh strategy vs ClickHouse |
| SC-6 | Approximate query mode — HLL cardinality, reservoir sampling, t-digest percentiles | `postgresql-hll` vs ClickHouse native; DDSketch MIT library |

---

## Partially shipped — v1.1 AI Topology Visualization (labels corrected 2026-07-15)

> **TV-1 (cross-capsule KG aggregation), TV-3 (topology node/edge kinds incl.
> `MCPServer`/`SERVED_BY`, v0.29.0), TV-4 (Sigma.js 2D dashboard,
> `packages/nova-dashboard/`), TV-5 (3D experimental view, v0.47.0 5-mode
> switcher) shipped.** **TV-2 (HMAC node pseudonym) and TV-6 (edge-weight
> metrics) remain `planned`.**

Goal: after collecting many capsules, show an interactive map of agents, tools, models,
compute nodes, and their communication patterns. Phase 5 + Phase 6 blockers now cleared.
**Needs research:** WebGL rendering strategy, graph layout algorithms, LOD at 100K+ nodes.

| Track | Feature | Research needed |
|---|---|---|
| TV-1 | Cross-capsule aggregation layer — merge N capsules into a topology knowledge graph | Incremental graph construction, deduplication strategy |
| TV-2 | Stable node pseudonym — HMAC-based `node_id` for hostname deduplication across capsules | Privacy model, opt-in design |
| TV-3 | Topology node/edge kinds — `inference_server`, `tool_server`, `compute_node`, `runs_on`, `infers_via`, `calls_tool` | Extend lineage schema |
| TV-4 | 2D interactive graph — Sigma.js v3 (MIT, WebGL, 100K nodes) | Force-directed layout algorithms, LOD strategy |
| TV-5 | 3D optional view — `3d-force-graph` (MIT, Three.js) | Performance at 10K+ nodes, interaction model |
| TV-6 | Edge weight metrics — call frequency, latency p99, cost per edge | Aggregation from OTel spans in capsules |

---

## The Accountability Spine (research-grounded, ADRs 0093–0095)

**Status: ADRs Accepted; all three feature cores shipped (released v0.55.0, experimental).
Follow-up slices released v0.56.0, 2026-06-19 (experimental).** Three linked features grounded
in the 2026 "accountable autonomy" research corpus
(D3 ex-post evidence is the load-bearing moat). Integrating overview and research→feature provenance record (both internal, not published). None is a third top-level format
(ADR-0034); all are additive/opt-in and reuse the shipped NovaSeal/Evidence machinery.
The follow-up slices add: the energy sampler + measured time-share attribution + Slurm `sacct`
capture + the signed `PREDICATE_ENERGY` bundle attestation (Spine-A); the FRE-902(14)
custody-record binding (FRE 902(14) model; not a statement of admissibility) now auto-embedded via `nova export-evidence --with-custody`,
the EU AI Act Annex IV + NIST RMF safety-case renderers (`nova safety-case export --format
annex-iv|nist-rmf`), the three token-gated read-only serve endpoints
(`/api/runs/{id}/energy|ledger|safety-case`), **and the React `SpineTab` dashboard panel**
(Spine-C) — corrected 2026-07-30, this was previously listed as deferred but shipped in the
same v0.56.0 release. The live Slurm `sacct` round-trip remains the only deferred piece
(hardware-gated).

| Track | Feature | Research wedge | ADR | Status |
|---|---|---|---|---|
| Spine-A | **Energy-Anchored Action Receipts** — measured-or-declared-unknown per-action joules + provenanced carbon, sealed into Seal/Evidence; honest-degradation default; Slurm `sacct` measured class (`nova energy probe/attest/verify/report`) | D3 × D7 (#1 wedge, no competitor) | ADR-0093 | **experimental** (core + follow-up: `EnergySampler` daemon, measured time-share attribution, Slurm `sacct` capture, signed `PREDICATE_ENERGY` bundle attestation, React EnergyTab panel; 80 tests) — *deferred:* live Slurm sacct round-trip (hardware-gated) |
| Spine-B1 | **Adversary-Anchored Accountability Ledger** — per-stream sidecar hash-chains + signed multi-stream checkpoint; tamper-evident against a compromised agent *and* a malicious operator (`nova ledger anchor/verify/status`) | D3 × D10 × D1 | ADR-0094 (A half) | **experimental** (core; 65 tests) — *deferred:* live-capture wiring, hub anchoring cadence |
| Spine-B2 | **Deterministic Replay Attestation** — signed `BIT_EXACT`/`BOUNDED_EQUIVALENT`/`NON_DETERMINISTIC` certificate + `replay_attestation.rego` release gate; back-links to the ledger via `ledger_ref` | D3-core (no deterministic agent replay exists) | ADR-0094 (B half) | **experimental** (`replay_attestation.py` + gate + `nova evidence attest-replay --certify/--anchor`; 10 OPA tests) — *deferred:* `--require-deterministic` CLI gate flag |
| Spine-C | **Safety-Case Compiler + Custody-Record Evidence Binding** — CAE tree from real sealed artifacts (energy receipts + replay attestations compose in as `evidence_kind` leaves at zero schema cost); in-schema honesty / κ + CI backing states (`nova safety-case build/verify/export`) | D4 × D9 × D3 | ADR-0095 | **experimental** (compiler core + follow-up: custody record modelled on FRE 902(14) auto-embedded via `nova export-evidence --with-custody`, Annex IV + NIST RMF renderers via `nova safety-case export --format annex-iv|nist-rmf`, three read-only serve endpoints `/api/runs/{id}/energy|ledger|safety-case`, React SafetyCaseTab panel; 99+ tests) |

---

## Known implementation gaps (2026-05-19 audit)

Comprehensive audit of all 593 nova-design documents vs. v0.20.x. The full report is a private maintainer note and is not published; the actionable items are summarised here:

### Tier A — Correctness ✅ ALL CLOSED (v0.22.0)

| # | Gap | Status |
|---|---|---|
| ~~A-1~~ | Dashboard: live delta events NOT pushed to WS clients — spawn-to-canvas ~10s, spec ≤5s | **fixed** v0.22.0 |
| ~~A-2~~ | Dashboard: TDP delta events sent as JSON text, not binary Arrow IPC | **fixed** v0.22.0 |
| ~~A-3~~ | Collector: no dead-letter queue; events silently dropped on backpressure (OQ-025) | **fixed** v0.22.0 |
| ~~A-4~~ | Postgres v002 partition DDL raises `NotImplementedError`; ADR-0051 still Proposed | **fixed** v0.22.0 |
| ~~A-5~~ | Lineage migration kit reads from Parquet, not ObjectCapsuleStore manifest chain | **fixed** v0.22.0 |
| ~~A-6~~ | `get_capsule()` does not walk prev_commit_hash chain on read (OQ-027) | **fixed** v0.22.0 |
| ~~A-7~~ | Collector NovaSeal signing uses Ed25519; Python NovaSeal uses ECDSA P-256 — no cross-algorithm path | **fixed** v0.22.0 |

### Tier B — Feature completeness ✅ ALL CLOSED (v0.22.0)

| Track | Status |
|---|---|
| ~~TV-5 3D view~~ | **shipped** v0.22.0 — LODController, TimeSlider, tv5Store (Zustand 5), msgpack, TTL retention, Prometheus |
| ~~Capsule KG v1~~ | **shipped** v0.22.0 — AliasTableResolver (asyncpg), ReviewQueue (SQLite), CapsuleEventConsumer (NATS), WAL CRDT |
| ~~Evidence Fabric scale~~ | **shipped** v0.22.0 — ClickHouse AggMergeTree MV, DualObjectStore S3, NATS JetStream, KuzuDB bulk COPY |
| ~~Collector~~ | **shipped** v0.24.0 — `NovaPySpool` (cffi+pure-Python), OCB builder config, 11 tests. NATS-on-Lustre still hardware-gated. |
| ~~Dashboard~~ | **shipped** v0.24.0 — 5 new TS test files; tc-001–tc-010 contracts; AdsValidator, FA2, renderer, TDP client (160 total) |
| ~~Metadata DB~~ | **shipped** v0.24.0 — SQLite 100K row test + 1% checksum; Postgres gate behind `NOVA_INTEGRATION=1` |
| ~~Lineage bench~~ | **shipped** v0.24.0 — real Gremlin queries (insert/provenance/blast_radius/replay_chain); 5 LDBC SNB BI adaptations; JanusGraph Helm chart (`deploy/helm/janusgraph/`). 4h smoke hardware-gated. |
| NovaSeal bypass dispatch | **shipped** v0.24.0 — `BypassNotifier` protocol, File+Webhook+Multi notifiers, env-var config |
| NovaSeal Cloud KMS | **shipped** v0.24.0 — AWS KMS, Azure KV, GCP KMS backends; `[seal-aws/azure/gcp]` optional extras |
| OCS zstd dict | **shipped** v0.24.0 — `ZstdDictRegistry`; `[ocs-compress]` extra; `compression_dict_id` in put/get |

### Tier C — Compliance / standards

Comprehensive research-backed audit completed in v0.25.0. Status per item after audit:

| Item | Status after v0.25.0 audit |
|---|---|
| FDA §11.50 signing intent | **implemented** — `SigningIntent` enum in `envelope.py`, v0.12.15+ |
| OQ-021 four-type edge schema | **resolved** — `schemas/lineage-edge.schema.json` updated v0.25.0 |
| RFC 3161 TSA signature verification | **partial** — signature check done; trust chain + CRL pending ADR-0070 |
| cap-001 PIIDetectionGate | **partial** — LEGAL-HOLD DRAFT; crypto-shredding strategy designed in ADR-0069 |
| Sigstore Rekor push | **partial** — Rekor integration exists; keyless signing pending ADR-0071 |
| HIPAA Safe Harbor cryptographic proof | **shipped v0.44.0** — `nova export-hipaa-proof`; all 18 Safe Harbor identifier categories; SHA-256 `proof_digest`; mandatory legal disclaimer |
| RO-Crate v1.1 FAIR export | **shipped v0.32.0** — `nova export-rocrate <capsule_dir>` |
| W3C PROV-JSON lineage export | **shipped v0.32.0** — `nova lineage export-prov <capsule_dir>` |
| AIBOM / CycloneDX ML-BOM v1.7 (cap-008) | **works today** — shipped v0.39.0; ADR-0073 Accepted; CRA SBOM duties apply 2027-12-11 |
| C2PA content credentials | **shipped v0.33.0** — `nova export-c2pa <capsule_dir>` (TSP signing deferred) |
| EU AI Act Art.12 compliance mode | **shipped v0.33.0** — `nova euaiact export` + `nova euaiact status` |
| Post-quantum cryptography migration | ML-DSA-65 signature beside an Evidence Bundle (`nova export-evidence --pq-key`) is **experimental**; seals and the migration itself are **planned** — ADR-0072 accepted; migration must begin 2029 |
| W3C DID/VC agent identity | **future design** — ADR-0075 accepted; EU binding 2031–2033 |
| Multi-region log sovereignty | **future design** — ADR-0077 accepted; v1.x |
| X.509 CA chain validation | **future work** — planned v0.26.x |
| cap-006/007 (NIS2 Phase 2+3, GDPR RoPA) | **shipped** — NIS2 Phases 1/2/3 (v0.15.0) and `nova export-ropa` (v0.25.1); row was stale, corrected 2026-07-15 |

### v1.0 trigger criteria status

| Criterion | Status |
|---|---|
| ≥ 3 independent design partner sign-offs | 0/3 independent (one maintainer self-validation recorded; it does not count — ADR-0034 §5) |
| OAS v1.0 `open-agent-spec-v1.md` + `oas-extensions-registry.md` | Not started |
| `nova migrate` v0.x → v1.0 capsule conversion | ✅ shipped v0.22.0 (51 tests; row was stale, corrected 2026-07-15) |
| LF AI & Data Sandbox application | Draft only; no sponsor yet |
| OpenSSF Scorecard ≥ 4 | Workflow configured (`.github/workflows/scorecard.yml`, v0.25.1); score itself not yet ≥ 4-verified |

---

## Storage scaling — action items (planned v1.x)

These are concrete engineering tasks that unblock production deployments at > 10K capsules.
None block v1.0; all are prerequisites for v1.1+ cluster-scale use.

| ID | Action item | Unblocks | Acceptance criteria |
|---|---|---|---|
| **Scale-S1** | ✅ **Shipped v0.32.0** — `runs_cache` SQLite table in `registry.db`; `build_runs_index()` populates on startup + 2s incremental refresh; `/api/runs`, `/api/runs/search`, `/api/stats` all query the index; disk-scan fallback when cache is empty. 17 unit tests (`tests/test_runs_cache.py`). | `/api/runs` stays < 200 ms at 100K capsules | `GET /api/runs?limit=50` p99 < 200 ms with 100K capsule directories on disk; benchmark in `tests/bench/` |
| **Scale-S2** | ✅ `v002_partition_ddl.py` Postgres partition DDL for MetadataStore — `_create_partitioned_runs()` implemented with `upgrade()`/`downgrade()` | 10K tenant × 1M run benchmark; ADR-0051 Accepted | `nova db upgrade` runs cleanly on Postgres; `tests/metadata_store/test_partition_ddl.py` green |
| **Scale-S3** | ✅ **Shipped v0.36.0** — `CapsuleWatcher` with pluggable `PollingBackend` (default) and `WatchdogBackend` (inotify/FSEvents; `pip install novafabric[watch]`); `nova ingest-capsule` CLI (single / `--all` / `--watch` / background in `nova serve`); `NOVA_WATCHER_BACKEND` + `NOVA_WATCHER_INTERVAL` env vars; `nova serve` delegates startup indexing to `CapsuleWatcher`. | Scale-S1 | `nova ingest-capsule <run_id>` indexes one capsule; background watcher indexes new capsules within 3 s SLA; `WatchdogBackend` SLA test in `tests/test_capsule_watcher.py` |
| **Scale-S4** | ✅ **Shipped v0.38.0** — `PostgresMerkleLog` (psycopg3); `open_merkle_log()` URI-dispatch factory; `verify_consistency()` with a sampled entry re-hash (the root pass is always full); `[seal-postgres]` extra; CLI `--db` default now honors `NOVAFABRIC_SEAL_DB_PATH` at invocation time. | NovaSeal at > 1M log entries | **Closed — latency criterion withdrawn (ADR-0268, owner decision 2026-10-09).** The original p99 < 200 ms at 1M entries was never met and is no longer a target: `nova seal log verify` keeps recomputing the Merkle root from every stored leaf hash, which is the guarantee, and the cost is documented instead — measured ~1.9 s at 1M entries end to end (CI runner + Postgres 16), 1361 ms of it in-process Python SHA-256. A sub-200 ms path would need a weaker check (sampled leaves against a signed tree head) and is not planned. Backend selection via `NOVAFABRIC_SEAL_DB_PATH=postgresql://...` works as specified. |

See [Cluster-scale migration](docs/ops/cluster-scale-migration.md) and [Dashboard Scale Characteristics](docs/dashboard.md#scale-characteristics-and-known-limits) for the full technical context.

---

## Trust-surface visualizations (ADR-0172/0173/0174)

**Shipped experimental (2026-07):**
- the **data/CLI half** of the Evidence Provenance Merkle proof tree (ADR-0172, feature F-04) —
  a pure read-only `merkle_layers()` in `trust/novaseal/merkle.py` (enumerates tree layers using
  the canonical `_compute_root` rule; a test locks `layers[-1] == [root]`), `trust/merkle_view.py`
  (`build_proof_tree` → `leaf/intermediate/seal-root/tsr` node model; field-path labels only, hash
  prefixes only, no value field), and `nova merkle-tree <doc.json>` (rich or `--json`; exit 1 on a
  seal-root mismatch). No capsule-schema change.
- the **data/CLI half** of the Trust Attestation Radar (ADR-0173, feature F-05) —
  `novafabric.trust.radar.build_trust_radar` projects a capsule's seven verification guarantees
  onto a fixed-axis radar model, and `nova trust-radar <verify.json>` renders it (rich or `--json`;
  exit 1 only on a `critical` seal-integrity failure). Zero new dependency, no schema change.
- the **data/CLI half** of the Redaction / Secret-scan X-Ray (ADR-0174, feature F-06) —
  `novafabric.masking.xray.build_field_xray` projects per-field protection state
  (`clear/redacted/secret_scrubbed/never_captured/unknown`) with a coverage meter, values never
  carried (enforced at the type level); `nova redaction-xray <doc.json>` renders it. No schema change.

**Future design:** the `ui/dashboard/` capsule-detail glyphs themselves — the interactive Merkle proof tree
(ADR-0172, client-side verify-on-click), the trust radar SVG (ADR-0173), the redaction heat-overlay
(ADR-0174).

## Documentation & spec reconciliation (2026-07 as-built audit)

A repo-wide code-vs-docs drift audit (2026-07-23) corrected the documentation to match the
shipped code. Three items were found as genuine **code/spec gaps** (not just stale prose); REC-1 and REC-2
are still open, REC-3 is closed:

| ID | Item | Nature | Action |
|---|---|---|---|
| **REC-1** | `parent-child-capsule-v1.md` prose describes an earlier field model (`capsule_role ∈ {STANDALONE,PARENT,WORKER,COORDINATOR}`, `lifecycle_state`/`ACTIVE`) that diverged from its own frozen JSON schema (`{PARENT,CHILD,STANDALONE}` + `distribution_role`, `status`/`RUNNING`). | Doc-vs-own-schema drift; an as-built reconciliation callout was added, but the §2–§4 prose still needs a full pass or a `0.2.1` spec revision. | Reconcile prose to the schema, or cut a `0.2.1` normative revision. |
| **REC-2** | `pending_parent_timeout`: the accepted spec decision (OQ-02) is **300 s**, but the shipped code (`capsule/orphan.py:98`, `FR-14`) defaults to **86 400 s / 24 h**. | Genuine spec-vs-code **conflict** — the accepted decision and the implementation disagree. | Decide which is correct; amend the ADR/spec **or** the code default so they match. Do not treat either value as settled until then. |
| **REC-3** | ~~`api/openapi.yaml` was a hand-maintained partial spec (~30 of ~64 operations).~~ **Resolved in v0.64.0:** the spec is generated from the live server app by `scripts/gen_openapi.py` (`app.openapi()`), so it covers exactly the mounted routes. | Closed. | Regenerate with `uv run python scripts/gen_openapi.py` after any server-route change. |

The at-scale lineage graph backends (KuzuDB/Postgres/AGE/JanusGraph) surfaced by the same audit
are tracked under **Cluster-scale phases** above.

---

## Future design — v1.x and beyond

These are design intent only. No implementation scheduled.

| Feature | Notes |
|---|---|
| Federation — multi-cluster evidence fabric | ADR-0021 §Federation |
| Distributed identity — SPIFFE/SPIRE per-node identity | ADR-0035 |
| AIBOM (AI Bill of Materials) | OAS v1.x extension |
| SLSA-for-AI attestations | OAS v1.x extension |
| eval-result schema freeze | After v1.0 Adopted status |
| Compliance bundles (SOC 2 Type II, ISO 42001) | v1.x post-certification |
| Redis / Kafka managed cloud hosting | Operator concern; NovaFabric is deploy-target agnostic |
| Dashboard at planetary scale (1M workers / 100K nodes) | ClickHouse OLAP, graph sharding (JanusGraph/NebulaGraph), distributed evidence store (Ceph RGW) |
| Agent lifecycle state machine (hot/warm/cold states, checkpoint_sequence) | ADR-0021 (the detailed cluster-scale notes are private and not published) |
| Cache architecture L1–L4 (node-local, Valkey distributed, cold archive) | ADR-0021 (the detailed cluster-scale notes are private and not published) |
| Cell-based fabric (cell scheduler, placement policy, nova rollout) | ADR-0021 (the detailed cluster-scale notes are private and not published) |
| Human impact ledger (`human_impact` capsule field, sampling policy) | ADR-0021 (the detailed governance notes are private and not published) |
| Jurisdiction policy (`jurisdiction` metadata, export_allowed enforcement) | ADR-0021 (the detailed governance notes are private and not published) |

### Enterprise readiness (2026-07 program)

> **Status update 2026-07-30 (corrected — the 2026-07-16 note below was stale, listing
> items as "remains planned" that had since shipped):** all twelve ADRs are **accepted
> (BDFL direction)** and every item this section originally deferred has since shipped,
> released, and been tagged: `nova restore` + the Postgres backup profile (ADR-0181,
> released same-day as the first slices, v0.61.0), storage-quota enforcement (ADR-0179,
> v0.61.0), the store-wired `EncryptingAdapter` (ADR-0185, v0.61.0), opt-in self-tracing
> (ADR-0182, v0.61.0), the AWS/Azure/GCP cloud-KMS wrap trio (ADR-0185, v0.71.0/v0.72.0),
> and SAML SSO assertion consumption (ADR-0138 §D5 license gate resolved via `signxml`,
> v0.73.0, experimental/opt-in, SecArch review still required pre-production). The
> ADR-0183 serve→router migration is an ongoing incremental process, not a one-shot
> item — multiple waves have shipped (legal-holds, audit-log, analytics, trust-surfaces
> routers) behind a ratcheting inline-route-count freeze test; it has no single "done"
> state by design. Security-Architect review remains a pre-production blocking condition
> for 0178/0184/0185/0186 (and is recommended for 0193). The assessment, phasing, and
> rationale live in
> the maintainers' internal enterprise-readiness plan;
> sign-off record kept internally. Both are private.

| Feature | ADR |
|---|---|
| Workspace/organization model + service accounts (tenant_id stays the sole RLS key) | ADR-0178 |
| API rate limiting & quotas (in-process token bucket, 429/`Retry-After`) | ADR-0179 |
| HA & upgrade posture (single-writer active-passive contract, expand-contract migrations) | ADR-0180 |
| Backup/restore & DR tooling (`nova backup` / `nova restore`, keys excluded by default, shred-preserving; full local coverage + automated pg restore + manifest-only profile) | ADR-0181, ADR-0216, ADR-0217 |
| Self-observability (`/metrics`, `/livez`, `/readyz`, `/v0/version`, opt-in self-tracing) | ADR-0182 |
| HTTP server consolidation (`server/` strategic, `serve/` frozen, strangler migration) | ADR-0183 |
| Secure-by-default local server auth (no anonymous admin) | ADR-0184 |
| Optional application-layer encryption at rest (KMS-wrapped DEKs) | ADR-0185 |
| Dependency & vulnerability management (pip-audit gate, Dependabot, trivy, CVE SLAs) | ADR-0186 |
| Support bundle (`nova support-bundle`, deny-by-default redaction) | ADR-0187 |
| API deprecation & sunset policy (RFC 8594 headers, deprecation register) | ADR-0188 · **removal gate experimental** (2026-09-24, v0.102.0) |
| Entitlement stance (no license keys, no enforcement, no phone-home — ever) | ADR-0189 |

---

## Planned — 2026 100-Feature Program (waves W1–W5)

> **Status label:** every item below is `planned` or `future design`, **except the first W1 additive
> slices now marked `experimental`** (implemented on `main`, API may change, not yet in a tagged
> release): DSSE/in-toto/SLSA bundle envelopes, signed eval cards + unified score schema, and the
> statistical regression gate + zero-token offline eval. This section records the design direction
> from a 2026-07 state-of-the-art sweep synthesized into 100 prioritized features across five
> delivery waves, each behind an accepted ADR + spike.

A 2026-07 landscape sweep (157 candidates across observability, standards, agent-reliability,
provenance, scale-systems, and governance) was synthesized into a prioritized program of 100
features (27 category-defining). Sequenced additive-first, structural-later:

| Wave | Theme | Representative planned features | Status |
|---|---|---|---|
| **W1** | Standards & interop envelopes + additive eval wins | **`experimental` (on main):** DSSE/in-toto/SLSA bundle envelopes, signed eval cards, statistical regression gate + zero-token offline eval (incl. metamorphic check-spec CLI), OTel-GenAI canonical span emitter + opt-in content bridge (NF-032/033), OTLP GenAI ingest endpoint `POST /api/otlp/v1/traces` (NF-034 — JSON **and protobuf** via `Content-Type`, ADR-0177; OpenInference mapping still `planned`), OpenLineage custom facets (NF-036), CycloneDX 1.7 AI-BOM citations/TLP/model-card + `aibom validate` (NF-056), dataset-provenance contamination-check (NF-028), Inspect-AI eval-log interop score-level bridge — `nova eval import-inspect`/`export-inspect` (NF-024; span-tree import still `planned`), capture-overhead CI gate (p95 < 2000 ms, `tests/bench/test_capture_overhead_gate.py` + `capture-overhead-gate` CI job). **All three former W1 `planned` items shipped 2026-07-15.** | implemented (`experimental`) |
| **W2** | Verifiable-evidence core + evaluation depth | **shipped `experimental`** (corrected 2026-07-30 — previously listed as future design): checkpoint + witness-quorum cosigning (NF-042/043, ADR-0097, v0.75.0 — the tiled-log/`nova monitor`/COSE-receipts parts of NF-041/044/045/047/048/050 remain future design); intervention-driven auto-debug/counterfactual root-cause attribution (NF-017–020/022, ADR-0101, v0.90.0–v0.93.0 — only NF-021's semantic conflicting-claim half stays future design). **`experimental` (on main):** SLSA-for-ML promotion provenance (NF-057), signed dataset provenance cards (NF-058). **future design:** offline-verifiable bundle, batch-invariant replay attestation, Sigstore model signing | partially implemented (`experimental`) |
| **W3** | Cluster-scale collector + storage plane | OTAP-native collector, two-tier agent→gateway topology, JetStream durable spool, eBPF black-box capture, Iceberg-v3 object capsule store | future design |
| **W4** | Agent identity/authz + compliance exporters | **shipped `experimental`** (corrected 2026-07-30 — previously listed as all future design): delegation-chain "acted-as" evidence (ADR-0106, v0.76.0), EU AI Act Art.12/72/50 exporters (ADR-0107, v0.80.0/v0.85.0/v0.86.0), GPAI Art.53 form (ADR-0107, v0.87.0), ISO 42001 mapping (ADR-0107, v0.84.0; ISO 42006 not addressed). **future design:** SPIFFE identity binding (ADR-0035) | shipped (`experimental`) |
| **W5** | Fine-grained lineage at scale + planet-scale | **shipped `experimental`** (corrected 2026-07-30): cell/row-level + transformation-level lineage facets (NF-061/062, ADR-0109, v0.77.0). **future design:** sparse-Merkle verifiable map (NF-049), KuzuDB hot lineage tier (NF-064), planet-scale multi-region catalog federation (NF-100) | partially implemented (`experimental`) |

Design artifacts (internal, not published): feature register, roadmap, ADRs 0096–0110. **Compliance note:** exporters produce
evidence that *supports* compliance workflows; they do not guarantee compliance with any regulation.

---

## Security & Provenance Knowledge Graph (SPKG)

> **Status label:** the **no-dependency Phase-1 slices are `experimental`** (on `main`, behind the
> optional `[spkg]` extra where RDF is involved; the detector needs no extra). Later phases remain
> `future design` / `planned`. Records the direction from a 2026-07 open-source landscape sweep
> (151 tools + 44 papers, all SPDX-verified against [ADR-0024]) synthesized in **[ADR-0111]** and spec
> kept in the internal design record (not published).

Unify siloed provenance (capsules, lineage, evidence, identity ADR-0106, AI-BOM ADR-0105,
cross-node proofs ADR-0110) into one queryable, temporally-versioned knowledge graph, and
add unsupervised graph-based anomaly detection and threat reasoning — grounded in the
provenance-based intrusion detection (PIDS) SOTA (Kairos, MAGIC, threaTrace, Euler) and
the emerging LLM-agent security literature. **Fully Tier-A / self-hostable / offline.**

| Phase | Theme | Representative features | Tier-A stack | Status |
|---|---|---|---|---|
| **P1** | Ontology + ingest | PROV-O + ATT&CK/D3FEND schema; capsule lineage→RDF; SHACL ingest gate; `nova kg build-provenance` | rdflib, pySHACL | **experimental** ✅ |
| **P2** | SPKG build/query | canonical RDF + operational LPG rebuilt from capsule; `nova kg build`; attack-path traversal | KùzuDB | **experimental** ✅ (single-node; 1M-edge host run + Apache AGE half `planned`) |
| **P3** | Entity resolution | dedup multi-vendor entities into one graph | in-house Fellegi–Sunter (stdlib) | **experimental** ✅ (Splink rejected — igraph GPL-2.0 transitive) |
| **P4** | Detection | unsupervised edge-level anomaly; `nova kg detect`; ATT&CK-mapped explanations | stdlib baseline shipped; PyGOD/TGN GNN `planned` | **experimental** ✅ baseline (GNN upgrade resource-gated) |
| **P5** | Hybrid retrieval | vector+graph threat hunting; dashboard anomaly overlay | pgvector, DuckDB-VSS, LightRAG/GraphRAG, Sigma.js | future design |
| **P6** | Attestation fusion | cross-node proofs as edges; findings anchored to adversary ledger | ADR-0110, ADR-0094 | future design |

**Shipped experimental (2026-07):** `nova kg build-provenance` (capsule→PROV-O RDF, SHACL-gated),
`nova kg build` (canonical RDF + KùzuDB LPG), `nova kg detect` (unsupervised anomaly scan, ATT&CK-labelled,
no extra required), `nova kg attack-path` (UC2 lateral-movement shortest path) and `nova kg blast-radius`
(UC3 downstream impact / upstream provenance). Every finding must map to a MITRE ATT&CK technique and/or
D3FEND countermeasure (ADR-0111 R2 — a bare anomaly score is SHACL-rejected).

**Rejected as defaults (fit but wrong license):** ArangoDB/Memgraph/SurrealDB/Fluree (BSL),
Quine (Commons Clause), Neo4j (GPL), Elasticsearch/Redis (AGPL/SSPL), igraph/Raphtory/Neo4j-GDS
(GPL), **Splink** (direct MIT but hard-depends on igraph GPL-2.0 → reimplemented in-house), Zingg (AGPL).
Tier-A substitutes chosen for every capability.

---

## Langfuse-parity, NovaFabric-native (research-grounded, ADRs 0112–0141)

> **Status label:** every item below is **`future design`** — design intent only, nothing
> implemented — **except ADR-0121, whose first slice is now `experimental`** (see Theme B).
> This epic records the outcome of a 2026-07 gap analysis of the Langfuse LLM-engineering
> **Status label:** items below are **`future design`** unless a row says otherwise (first
> exception: ADR-0112's first slice shipped as `experimental` on 2026-07-15). This epic records
> the outcome of a 2026-07 gap analysis of the Langfuse LLM-engineering
> **Status label:** every item below is **`future design`** — design intent only — except where a
> row's Status column says otherwise (currently: ADR-0129 `nova query` and ADR-0130 `nova view`,
> both **experimental** since 2026-07-15). This epic records the outcome of a 2026-07 gap analysis of the Langfuse LLM-engineering
> platform (136 catalogued features) filtered through NovaFabric's philosophy: **only capabilities
> that fit local-first / evidence / replay / Tier-A were kept, and each was reframed natively** (e.g.
> variant *attribution* is record-only, never allocation; "analytics" is an offline CLI query over the
> local capsule store, not a live SaaS dashboard). Rejected as anti-philosophy: live dashboards/alerting
> as the primary surface, cost *recommendations*, inference serving/gateways, variant *allocation* /
> A-B orchestration, agent orchestration, vector-DB/RAG management, SaaS-first hosting.

Design artifacts (internal, not published): umbrella record, consolidated plan, ADRs **0112–0141** + companion specs.
Authored in six themed batches:

| Theme | ADRs | Features | Status |
|---|---|---|---|
| **A — Prompt & asset lifecycle** | 0112–0116 | Prompt as versioned content-addressed asset; deployment labels; protected labels (maker-checker); prompt composability with capture-time snapshot; variant *attribution* (record-only) | **0112 first slice shipped as `experimental`** (2026-07-15): `nova prompt register\|get\|list\|history\|diff`, graduated `schemas/prompt-asset.schema.json`, immutable content-addressed versions over the existing registry (promote alias + replay-exact wiring pending). **0113 P1 shipped `experimental`** (2026-07-15): `nova label set\|get\|list\|history`, additive append-only `asset_label_history` table, auto-maintained `latest`, `resolve_asset_ref()` resolution-freeze API + graduated `asset-label-move`/`resolved-asset-ref` schemas (capture wiring P2 + server P3 pending). **0114 P1–P2 shipped `experimental`** (2026-07-15): `nova label protect\|propose-move\|approve-move\|status`, Ed25519 maker-checker moves with crypto-level SoD (ADR-0058 keyring), atomic apply into `asset_label_history`, additive append-only `asset_label_protection`/`asset_label_move_approvals` tables, graduated `label-protection-config`/`protected-label-pending-move` schemas (NovaSeal evidence P3 + server RBAC P4 pending). **0115 P1–P3 shipped `experimental`** (2026-07-15): `{{@prompt:<name>@<version\|label>}}` references, register-time DAG gate (cycle/depth-8/unknown-ref fail-closed), frozen `composition` block, `nova prompt compose\|tree` + `resolve_composition()`/`rebuild_from_manifest()` byte-identical rebuild, graduated `prompt-composition-block`/`resolved-composition-manifest` schemas (capsule wiring at capture + replay verification P4 pending). **0116 variant attribution `experimental`** (2026-07-15: additive `variant` capsule block, `nova capture --experiment/--variant`, `nova diff --group-by variant`, query dimension). **Theme A complete (first slices)** |
| **B — Evaluation & scoring** | 0117–0121 | Score configuration catalog; human annotation queues; external score-submission API; dataset-experiment regression harness; append-only capsule/asset comments | future design — **ADRs accepted** (2026-07-13, /mska-approve). **0117 score-config catalog `experimental`** (2026-07-15: `nova eval score config add\|list\|get\|show`, immutable content-digested versions in the registry, opt-in `--validate-scores` on `nova eval score add`). **0121 first slice `experimental`** (2026-07-15): `Comment` record + optional `comments.jsonl` + `nova comment add \| list` with the ADR-0009 secret gate; `asset://` comments (P3) and `nova comment thread` still planned. **0118 annotation queues `experimental`** (2026-07-15: `nova annotate queue create|add|list|show` + `next|submit|confirm|skip`, ADR-0117-validated typed scores landing in scores.jsonl with human provenance, maker-checker Ed25519 SoD). **0120 dataset-experiment harness `experimental`** (2026-07-15: `nova experiment run|list|show|compare`, one capsule per item with ADR-0108 provenance facet, SPRT verdicts via ADR-0080 feeding the Rego regression gate). **0119 score-submission API `experimental`** (2026-07-15: `novafabric.scores.submit`, `nova score submit`, `POST /api/runs/{id}/scores` + `/v0/capsules/{id}/scores`, fail-closed six-rule validation, idempotency keys, additive `supersedes`). **Theme B complete (first slices)** |
| **C — Capture completeness** | 0122–0128 | Session capsule; session replay; agent execution-graph reconstruction; multi-modal capture (content-addressed blobs); deployment-environment field; observation log levels; tool-call schema validation | future design — **ADRs accepted** (2026-07-13, /mska-approve). **0126 P1 shipped `experimental`** (2026-07-15): additive optional `deployment_environment`/`environment_source` capsule fields + `nova capture --environment` / `NOVAFABRIC_ENVIRONMENT` / SDK arg; P2 query/filter + P3 policy hook remain future design. **0128 tool-call schema validation `experimental`** (2026-07-15: record-only verdicts at capture, `schema_drift` at replay incl. exact-mode hard refusal, `nova validate --schemas [--fail-on-schema-violation] [--write]`, local-only ref resolution). **0122 session capsule `experimental`** (2026-07-15: additive `session_id`/`sequence` fields, `nova capture --session-id/--session-sequence`, `nova session new|add|list|show`, content-addressed session manifests). **0123 session replay `experimental`** (2026-07-15: `nova session replay` — per-turn engine orchestration in sequence order, refusal/divergence honesty, session replay result schema). **0125 multimodal capture `experimental`** (2026-07-15: content-addressed media references on model calls, opt-in `--capture-media` blob storage in the Merkle chain, `nova media list`). **Theme C complete — ALL 30 Langfuse-parity ADRs (0112–0141) now have shipped first slices.** **0124 agent graph `experimental`** (2026-07-15: `nova graph agent` — deterministic digested DAG from recorded spans, dot/mermaid). **0127 log levels `experimental`** (2026-07-15: additive `log_level`/`status_message`/`log_level_source` on model+tool calls, write-time domain gate, OTLP error-span mapping, `nova query` filter). **0124 agent execution-graph P1–P2 shipped `experimental`** (2026-07-15: `nova graph agent [--format json\|dot\|mermaid] [--digest] [--stats]`, deterministic content-addressed within-run DAG projection over `model-calls`/`tool-calls`/`trace` with synthetic-root `reconstruction_notes` — never inferred edges; graduated `schemas/agent-execution-graph.schema.json` + 11 fixtures; P3 replay/diff annotation + P4 cache/dashboard view remain future design) · **0122 P3 + P4 bundle, 0123 P5, 0126 P3, 0127 P4 emit — experimental** (2026-09-24, v0.102.0: session index + `nova session reindex`; `nova session export\|verify-bundle\|import`; `session replay --from/--to/--turn-mode/--dry-run`; `input.resource.deployment_environment`; OTel severity on emitted spans) |
| **D — Offline query & analytics** | 0129–0133 | Offline metrics query DSL (CLI, no server); saved views/queries; score/cost trend reports; token usage-type accounting; local model-pricing catalog | **0129 `nova query` shipped `experimental`** (2026-07-15, first slice: parser + in-memory DuckDB/SQLite index + execution + `--json`); **0130 saved views `experimental`** (2026-07-15: `nova view save|run|list|show|rm`, one YAML per view under `.novafabric/views/`, deterministic `view_hash`, fail-closed save through the 0129 parser); **0132 usage-type accounting `experimental`** (2026-07-15: additive `nova.usage` block on model calls + `usage_totals` manifest roll-up — cached/cache-write/reasoning/audio/image tokens, absent≠zero; cost report `cached_tokens` wired); **0133 pricing catalog `experimental`** (2026-07-15: `nova pricing list|show|add` + `nova cost estimate`, layered effective-dated catalog, recorded-cost-never-overwritten, digest-labeled estimates); **0131 `nova trend` shipped `experimental`** (2026-07-15: cost/score:<name>/latency bucketed by day/week/asset over local capsules on the 0129 extraction path; TrendReport JSON + optional single self-contained static HTML with stdlib inline SVG, no JS; explicit gap buckets; `--view` selector; schema graduated to `schemas/trend-report.schema.json`) — **Theme D complete**; ADRs accepted (2026-07-13, /mska-approve) |
| **E — Governance & lifecycle** | 0134–0139 | Data-retention policy scheduler; pluggable PII masking pipeline; cost/energy budget policy gate; lifecycle event webhooks; SAML SSO (server mode); SCIM provisioning (server mode) | **ADRs accepted** (2026-07-13, /mska-approve). **0135 masking pipeline `experimental`** (2026-07-15: `nova capture --masker/--masking-config`, `novafabric.maskers` entry-point group, `masker_findings[]`/`masker_errors[]` in the redaction proof). **0137 first slice `experimental`** (2026-07-15: `nova events tail\|emit`, opt-in `NOVA_EVENTS_*` file/webhook sinks, HMAC signing, `capsule.created`/`capsule.validated` wired; local command sink `NOVA_EVENTS_COMMAND` `experimental` (v0.111.0); remaining wiring planned). **0136 budget gate `experimental`** (2026-07-15: `PolicyResource.budget` recorded cost/energy rollup + `budget_gate.rego` deny-over-ceiling with honest no-data pass; promote auto-consult planned). **0134 retention scheduler `experimental`** (2026-07-15: `nova retention plan|apply|status|explain`, `bindings:` block in retention-policy.yaml, WORM/legal-hold precedence, hash-chained audit; server-mode scheduling planned). **0138 SAML SSO first slice `experimental`** (2026-07-15: additive `server.saml` config block, `nova server saml-metadata` + `GET /v0/auth/saml/metadata`, fail-closed attribute→role mapping, assertion validation policy V3–V9/V11, closed redacted audit record; **live login/ACS refuse with 501** — XML-signature verification is blocked on the ADR-0138 D5 library license gate, never skipped). **0139 SCIM first slice `experimental`** (2026-07-15: /scim/v2 Users CRUD+filter+discovery, deprovision revokes roles with last-admin refusal; Groups P3 planned). **Theme E complete (first slices)** |
| **F — Portability & sharing** | 0140–0141 | Self-contained shareable capsule viewer (single-file HTML); batch capsule export to blob storage with signed manifest | **0140 first slice `experimental`** (2026-07-15: `nova export --html`, P1 projection + P2 single-file HTML; P3 verification panel + P4 graph view still future design); **0141 `experimental`** (2026-07-15: `nova export-blob` + `nova verify <export-manifest.json>` — local dir + S3; `azure://`/`gcs://` planned per ADR-0141 P2) — ADRs accepted 2026-07-13 |

All slices are **additive and optional** (no Run Capsule / Asset Spec / CLI break), **local-first**
(work with `pip install novafabric`, no server, no internet for core behavior; server mode is an
optional enhancement), and **Tier-A only** per [ADR-0024]. **Note:** these features *support*
prompt-engineering, evaluation, and governance workflows; they do not turn NovaFabric into an
observability or experimentation platform — see `governance/langfuse-parity-record.md` for the
philosophy fit of each.

---

## Dashboard Enterprise Program (2026-08, ADRs 0228–0239)

> **Status label:** every item below is **`planned`** — and every ADR in the range is
> **`proposed`, not accepted**. Nothing is implemented and nothing is scheduled. This epic
> records the outcome of a 2026-08 audit of `nova serve` against the two leading LLM-
> observability dashboards (LangSmith, Langfuse; contrast reads on Arize Phoenix,
> Braintrust, W&B Weave), filtered through NovaFabric's philosophy.

**The finding that ordered the program.** The dashboard authenticates but does not
authorize. One shared bearer token grants every endpoint, including `DELETE /api/runs/{id}`,
`POST /api/compliance/pii/erase`, and `POST /api/seal/{id}/bypass`.
`POST /api/admin/roles` **writes** RBAC assignments into `server/rbac_store` and nothing in
`serve/` ever **reads** them — so the roles UI is decorative. **Corrected 2026-08-06:** the
further claim that this mints a server-mode admin role is **conditional, not flat** —
`server/auth.py:348` takes roles from the JWT, and `rbac_store` is read only via the
ADR-0178 workspace fallback, which short-circuits unless `workspace_store.feature_in_use()`.
So the escalation is **dormant in simple deployments and live in exactly the enterprise
deployments using workspaces/orgs/service accounts**; an unauthorized cross-mode write to a
security-relevant table (and to ADR-0060's `LastAdminError` lockout invariant) is a real
defect either way. ADR-0060 had already documented and deferred this gap at v0.14.
**Closed 2026-09-06 (ADR-0230).** The chart defaulted to `mode: dashboard` with
`serve.insecure: true` — a combination matching **none** of ADR-0042's four named, tested and
supported deployment tiers. It now defaults to `mode: server`, `serve.insecure: false`;
`insecure: true` makes `helm template` **fail** unless an awkward acknowledgement value is set,
and an upgrade across the flip refuses until the operator states their intent. This was the
v0.98.1 "advanced, not closed" audit finding; it is now closed.

| Theme | ADRs | Scope | Status |
|---|---|---|---|
| **A — Enterprise access control** *(blocking)* | 0228–0231 | Scope model bound to ADR-0027's Layer A/B/C; tenant scoping via the shipped RLS + `begin_tenant_context()`; secure-by-default Helm posture; OCSF 1.7.0 audit events with before/after state *(as specified in 2026-08; the shipped emitter is OCSF 1.1.0 — see Status)* | **0228 first slice `experimental`** (2026-09-06): four scopes (`read`/`operate`/`admin` cumulative + orthogonal `audit`) enforced by one declarative 313-route table and one app-level dependency; an unclassified route denies; issued tokens carry a scope; a 403 is audited. The dashboard's role-assignment surface is `admin`-scoped, closing the conditional cross-mode escalation modelled as `E-14`. Local single-user behaviour is byte-identical. **Deferred:** reading `role_assignments` back as scopes and D6's project override (both land with 0229), WebSocket scope, a `read`/`read-content` split. **0229 first slice `experimental`** (2026-09-06): eight read-path stores each declare `aware`/`agnostic`/`unsafe`, **checked against real schema rather than restated**; multi-tenant mode (`NOVAFABRIC_SERVE_TENANCY=multi`) is **refused at startup** while any store is unsafe, naming each and why; `/api/doctor` reports the posture in both modes. Measuring it found **four** tenant-aware stores where the ADR credited one. ⚠ **Deviation:** the refusal is deployment-level, not the per-endpoint 503 D2 specifies — 503-ing only the KG and lineage panels would keep serving `/api/runs` unscoped and read as "the rest is fine"; per-endpoint 503 ships once the runs index is resolved (OQ-1). **0230 `experimental`** (2026-09-06): the chart now defaults to `mode: server` + `serve.insecure: false`; `insecure: true` **fails `helm template`** unless an awkward acknowledgement value is set, and an upgrade across the flip refuses until the operator states their intent. The old default matched **none** of ADR-0042's four supported tiers. The false "read-only dashboard" claim — **9 live instances that had outlived three manual sweeps** — is fixed and guarded. ⚠ **breaking for existing chart users**, with the restoring values in the failure message. **0231 `experimental`** (2026-09-06): dashboard audit records now carry `actor.identity_source` (`shared-token`/`credential`/`federated`, with the id **absent** for a shared token), `prior`/`current` state captured at the mutation site and passed through the ADR-0187 redaction ruleset with a proof block, and top-level `required_scope`/`held_scope` on every ADR-0228 denial — all on the **shipped ADR-0191 egress**, with no new format or sink. ⚠ Fixed a live honesty defect: the OCSF export presented a shared-token fingerprint as `actor.user.name`. ⓘ The OCSF schema version emitted is **1.1.0**, not 1.7.0 as this row previously implied; a bump is its own decision. **Theme A complete.** |
| **B — Scale & navigation UX** | 0232–0234 | URL-serialized view state + filter grammar over the ADR-0129 DSL; three-way node/root/tree filter scope over parent/child capsules; bucketed aggregate strip + the **honest-degradation rule** | **0234 D2/D3 `experimental`** (2026-09-06): the honest-degradation rule ships as a shared primitive (`serve/aggregates.py`) — a refusal carries **no value**, and both a reason and an actionable **remedy** are required at construction. Implemented backend-first because D2 governs *every* aggregate, not just the strip. ⚠ **It immediately found a live defect: a run on a model with no catalog price reported `$0.00`, which reads as free** — `_estimate_cost` returns 0.0 for unknown models into a non-nullable column. Fixed additively (`is_priced`, a `priced` flag, `unpriced_calls`). Two more closed in `cost-summary`: an unconfigured store returned an empty result indistinguishable from "cost nothing", and the 100-id cap was silent. **0233 `experimental`** (2026-09-06): `nova query --scope node|root|tree` — three answers to "a filter matched inside a hierarchy", with scope in the **plan** so a dashboard view is CLI-reproducible. Expansion is bounded (5,000) and breadth-first per distinct root, not per matching row; **an incomplete tree renders as incomplete** (children still arriving, orphan placeholders, or capsules outside the time window are each named). `INDEXER_SCHEMA_VERSION` 1→2 — load-bearing here, since a v1 row would rehydrate with every capsule looking like a root. **0232 D1/D3 `experimental`** (2026-09-06): a filter-bar grammar (`status:error -model:gpt-4`) compiling to the same predicates `nova query --where` produces, with the **ceiling enforced structurally** — the bar decides syntax, the DSL decides semantics, so it can neither exceed nor undercut the CLI. Suggestions are bounded and report truncation. ⚠ **D1's own example contradicts D1's rule twice** — the DSL has no glob operator and cannot filter on a metric at all — so both forms are refused with a message explaining the ceiling. **0232's D2/D4 and 0234's D1 strip + D4 remain `planned`** (`ui/dashboard/`). |
| **C — Dashboards as code** | 0235–0236 | Widgets/dashboards as portable versioned JSON + a `nova dashboard` CLI group; chart-from-table promotion + a generic `Ratio` metric primitive | **0235 `experimental`** (2026-09-06): widgets and dashboards are portable versioned JSON files under `$NOVAFABRIC_HOME/dashboards` — **files are the storage, not an export format** — with a `nova dashboard list|show|apply|export|validate` group. `apply` is idempotent and validates a whole directory before writing any of it. **A widget is untrusted input**: schema first, then ADR-0129's closed allow-list, so it cannot express a query the CLI forbids; `id` is path-constrained at the schema layer. Unknown fields round-trip, so a mixed-version team cannot silently destroy each other's work. **UI write path `experimental`** (2026-10-02): the Dashboards view adds/edits one document through `POST /api/dashboards/validate` (dry run, `read`) and `POST /api/dashboards/apply` (`operate`, atomic, every outcome audited), calling the CLI's own loaders and store — no second validator; a diff preview, a stale-preview 409 and size/id/symlink/built-in refusals included. **Deferred:** fork-on-edit of built-in dashboards (D5; built-ins are refused, not forked), delete from the UI, and directory/bulk apply (stays `nova dashboard apply`). **0236 D3/D4 `experimental`** (2026-09-06): `ratio(a, b)` joins the DSL as a derived aggregate over already-selected operands — rate metrics become a composition instead of a schema-change queue. **Undefined is not zero**: a zero or absent denominator yields no value, never `0%`; a measured zero still reports as zero. ⚠ **Two ADR corrections**: D3's own example (`Ratio(count where status:error, count)`) needs a per-aggregate `where` the DSL does not have and this ADR does not add; and `INDEXER_SCHEMA_VERSION` is deliberately **not** bumped, because a derived metric extracts nothing new and bumping would discard every user's query cache. **D1/D2/D6 (chart toggle, promotion, rendering) remain `planned`** (`ui/dashboard/`). |
| **D — Evidence-native differentiation** | 0237–0239 | Evaluator runs captured as Run Capsules (a replayable score); one comparison surface over `diff/_engine`; evidence cart → signed Evidence Bundle | **0239 cart model `experimental`** (2026-09-06): a cart of **references**, resolved **once** at one coherent read point — a cart of copies attests to a state that never existed. The manifest discloses `operator_assembled` / `exhaustive: false`; an unresolvable reference is marked, never dropped; an active legal hold travels with its item. ✅ **Export unblocked 2026-09-06 (ADR-0011 Am.1)**: one bundle, `subject` as an array — which `evidence-bundle.schema.json` **already allowed**, so no format change was needed and the shipped `nova verify` reads a set bundle unmodified. N-bundles-plus-manifest was rejected as *"a third top-level format"*. ⚠ Found while reading: `--include-runs`, cited in the schema's own description, is a phantom flag that exists nowhere in `src/`. Not yet wired to a verb or route (D6's `admin` scope + audit apply when one lands). **0237 blocked on a calibration dataset, not engineering** — `EvalCard` requires a `JUDGE` card to carry `calibration`, i.e. **measured human agreement over n samples**, and no such dataset exists; nothing writes `nova.judge` at all (the ADR said "underused" — corrected to **unused**). **0238 remains `planned`** (`ui/dashboard/`). |

**Every one of the twelve is an "extends", not a "net-new" subsystem** — the primitives all
ship and are in several cases stronger than the comparators'; they are simply not reachable
from the surface where the relevant knowledge is produced. The program introduces **no new
dependency**.

**Hard sequencing:** 0230 must not land before 0228+0229 (flipping the deployment default
is only responsible once there is something safe to flip to); 0231 depends on 0228 for a
real actor; 0239 depends on 0228, 0232, and 0234.

**Deliberately declined** (recorded so they are not re-proposed): real-time monitoring and
alerting, a prompt playground, and hosted SaaS all remain **Not planned** — see the top of
this file and `strategy/non-goals.md`. The one portable idea inside alerting (LangSmith's
historical threshold preview) is captured as ADR-0234 OQ-2 against the shipped budget gate
(ADR-0136). A charting library remains rejected (ADR-0038, ADR-0201).

**⚠ Integration assessment (2026-08-06) — the cohort is NOT implementation-ready.**
`spec/dashboard-program-integration-assessment.md` audited these twelve ADRs against the
code and found three that **duplicate or contradict accepted, shipped ADRs**: ADR-0231
substantially re-proposes **ADR-0191** (audit-log SIEM egress — OCSF/CEF export, rotation,
redaction, integrity-on-export, all shipped); the competitive scan and catalog wrongly
called alerting "declined" when **ADR-0192** ships an `ops.*` bus with Slack/PagerDuty/email
adapters and a dashboard Alerts tab; and ADR-0232's `field:value` grammar **directly
contradicts ADR-0204**'s normative *"user input is data, never syntax"* rule, which makes
`-` and `:` literal. Plus: ADR-0237's blast radius is **ten** capsule-dir consumers rather
than one metrics path (including compliance exports); ADR-0228's three-scope lattice cannot
represent `server/rbac.Role.auditor`, which is deliberately outside the hierarchy; and
ADR-0233/0236 both require an `INDEXER_SCHEMA_VERSION` bump against the just-merged ADR-0225
cache. Eight of twelve ADRs now carry correction notes. Ten pre-implementation artifacts are
missing, four of them hard gates — draft schemas + fixtures, a **dashboard-mode threat-model
delta** (`THREAT_MODEL.md` has one for server mode and none for the mode Helm defaults to),
an ADR-0230 migration note, and per-ADR test plans. **Root cause worth recording: the cohort
was written by checking "does the primitive exist?" rather than "what breaks downstream?", and
took a `ROADMAP.md` label as fact without checking code — the exact failure the project's own working rules warn
about.**

**Pre-implementation gates (2026-08-06): 8 of 10 closed.** Draft schemas + fixtures (`52/52` verified, re-checkable by the maintainers from internal fixtures), a **dashboard-mode threat-model delta** (`nova serve` had shipped since v0.7 with none), a deployment-migration note, a test plan, and a delivery plan covering rollback, RFC-vs-PR, performance budgets, and doc surfaces. **7 of 12 ADRs require an RFC.** Two gates stay open and are *not* self-closeable: a **security review** of the authorization model (must be done by someone who did not design it) and a **`serve` OpenAPI contract** (~206 undocumented endpoints — deserves its own ADR, copying the conformance-test pattern ADR-0227 just established for `server/`).

**Companion breadth sweep (2026-08-06).** `spec/dashboard-improvement-catalog.md` — a
30-round, deliberately low-bar sweep producing **206 entries**: 160 new, 17 already
covered by the ADRs above, 27 refining them, 2 declined. It answers a different question
than the ADR cohort ("what would make this better to use on Tuesday?" rather than "what
is architecturally significant?"), and the finding is that **only one of its ten
highest-leverage items sits in the ADR cohort at all** — the first pass optimized for
significance, which systematically filters out the papercuts. Five entries are flagged as
warranting their own ADR, none authored: declared response models + operation IDs for
`serve` (~206 endpoints, the same defect class ADR-0227 just fixed for `server/`), a
keep-or-cut decision on the TV-5 3D view, hot-field denormalization, an annotation-queue
surface, and cohort HTML export. **Unvalidated proposals** — read from code and docs, not
tested with users.

Design artifacts (internal, not published): consolidated plan, ADRs **0228–0239**, companion specs (`dashboard-authz-v0`, `audit-event-ocsf-v0`,
`dashboard-widget-v0`, `view-state-url-v0`, `evidence-cart-v0`), the competitive-scan dossier
`vision/library/2026-08-06-llm-observability-competitive-scan.md`, and ten idea cards under
`vision/ideas/2026-08-06-*.md` (of which nine scored **go** and one — the time-travel
dashboard — scored **watch**).

---

## Next-100 Agentic Frontier (2027 program, ADRs 0142–0151)

> **Status label:** every item below is **`future design`** or **`planned`** — design intent only,
> nothing implemented. This epic records the outcome of a 2026-07 web sweep of the *agent-to-agent
> era* (A2A 1.0, AGNTCY, MCP 2026-07-28, memory-type architectures, the guardrail three-layer stack,
> OWASP-LLM, NIST FIPS 204/205, W3C VC-DI-BBS, EU AI Act Art.14/50/86), filtered through NovaFabric's
> philosophy: **only capabilities that fit local-first / evidence / replay / record-only / Tier-A were
> kept.** It is strictly *additive* to the 2026 program (NF-001..100) and the Langfuse-parity cohort
> (NF/ADR 0112–0141) — zero feature or ID overlap (grep-verified).

Design artifacts (internal, not published): study
(register = **NF-101..NF-200**; SoA/gap/PRD/architecture/eval/build outputs),
roadmap `architecture/next-100-feature-roadmap.md`, ADRs **0142–0151** + companion specs
`spec/features/NF-1NN-….md`. Sequenced into five waves **W6–W10** (continuing W1–W5):

| Wave | Clusters (ADRs) | Features | Status |
|---|---|---|---|
| **W6 — Multi-agent + memory/context evidence** | C1 A2A message/handoff (0142) · C2 memory/context provenance (0143) | NF-101–120 | future design — **ADRs accepted** (2026-07-15, /mska-approve) |
| **W7 — Behavioral-equivalence replay + runtime-safety evidence** | C3 equivalence replay (0144) · C4 guardrail/safety evidence (0145) | NF-121–140 | future design — **ADRs accepted** (2026-07-15, /mska-approve) |
| **W8 — Agent cost/SLA + drift/continuous assurance** | C5 cost/energy/SLA (0146) · C6 drift/assurance (0147) | NF-141–160 | future design — **ADRs accepted** (2026-07-15, /mska-approve) |
| **W9 — Multi-modal/tool-schema + standard interop + human-agent** | C7 C2PA/tool-schema (0148) · C8 A2A/AGNTCY/OCI/SCITT interop (0149) · C9 human-agent accountability (0150) | NF-161–190 | **partly experimental** — **C7 complete — all 10 ship** (`nova provenance`, `nova toolschema`, `nova diff --media`, `nova capture-ui`) · C8 ships NF-171/172 (`nova a2a-card`, `nova a2a-objects`) · C9 future design. **ADRs accepted** (2026-07-15, /mska-approve) |
| **W10 — Verifiability frontier** | C10 PQC / ZK / TEE / selective-disclosure (0151) | NF-191–200 | future design — **ADRs accepted** (2026-07-15, /mska-approve) |

All slices are **additive and optional** (no Run Capsule / Asset Spec / CLI break), **record-only**
(NovaFabric records what agents, guardrails, breakers, and humans did — it never orchestrates,
enforces, adjudicates, remediates, or optimizes), **local-first**, and **Tier-A only** per [ADR-0024]
(PQC/ZK/BBS+ libraries and proprietary detectors are pattern-only until a specific Tier-A
implementation is cleared). Deliberately excluded as out-of-mission (see the study's
`output/03_gap_analysis.md` boundary appendix): runtime enforcement/PEP, agent orchestration,
RAG-corpus management, cost optimization, and dispute adjudication.

---

## Third-100: Agentic Evidence Ecosystem & Vertical Depth (2027-H2 program, ADRs 0152–0161)

> **Status label:** every item below is **`future design`** or **`planned`** — design intent only,
> nothing implemented. A 2026-07 web sweep of the *evidence ecosystem* around agentic systems, filtered
> through NovaFabric's philosophy (local-first / evidence / record-only / Tier-A). Strictly *additive*
> to the 2026 core (NF-001..100) and the 2027 frontier (NF-101..200) — zero feature or ID overlap
> (grep-verified). The two regulated-sector packs (finance, health) are **evidence exporters** in the
> shipped `nova export-*` pattern (NF-090..094) — **not** a compliance product (regulations are design
> input, per non-goals).

Design artifacts (internal, not published): study (register **NF-201..NF-300**; SoA/gap/PRD/architecture/eval/build outputs), roadmap
`architecture/third-100-feature-roadmap.md`, ADRs **0152–0161** + specs `spec/features/NF-2NN-….md`.
Sequenced into five waves **W11–W15** (continuing W1–W10):

| Wave | Clusters (ADRs) | Features | Status |
|---|---|---|---|
| **W11 — Provenance into the run** | E1 training/model-provenance (0152) · E2 retrieval-source authority (0153) | NF-201–220 | future design — **ADRs 0152/0153 accepted 2026-07-13** (`/mska-approve`); build unblocked · **0152 P1/P2 library shipped** (`model_provenance` facet, checkpoint chain, fingerprint pin) · **`nova model chain show|verify` experimental** (new in v0.112.0: read-only walk + recorded-head check; `provenance`/`fingerprint`/`rlhf`/`reconcile` verbs stay planned) |
| **W12 — Integrity & investigation** | E3 eval/benchmark integrity (0154) · E4 DFIR/forensics/chain-of-custody (0155) | NF-221–240 | future design — **ADRs accepted** (2026-07-13, /mska-approve) · **0154 NF-224 `nova eval inter-rater` experimental** (new in v0.111.0: Krippendorff's alpha + reliability tier over a capsule's human scores, report only; the `inter_rater` facet stays future design) · **0154 NF-226 `nova eval dataset-version verify` experimental** (new in v0.112.0: walks a supplied version-chain document, flags a split swap, checks Ed25519 entry signatures with `--public-key`; the `dataset_version_integrity` capsule facet stays future design) |
| **W13 — Reach & ecosystem** | E5 third-party verifier/consumer ecosystem (0156) · E6 edge/on-device/offline (0157) | NF-241–260 | future design — **ADRs accepted** (2026-07-13, /mska-approve) |
| **W14 — Reporting & regulated sectors** | E7 responsible-AI/ESG (0158) · E8 finance evidence pack (0159) · E9 healthcare evidence pack (0160) | NF-261–290 | future design — **ADRs accepted** (2026-07-13, /mska-approve) · **0159: NF-276 `nova export-model-independence` + NF-277 `nova export-retention` experimental** (2026-09-24, v0.102.0) |
| **W15 — Data governance at fleet scale** | E10 data-governance & subject-rights at scale (0161) | NF-291–300 | future design — **ADRs accepted** (2026-07-13, /mska-approve) |

W12 progress: **NF-230** `nova eval suite-chain verify` is **experimental** (new in v0.112.0) — it verifies a
suite-provenance document (suite → tasks → scorers, digests re-hashed, scores walked to their scorer);
the `facets.eval_suite_provenance` capsule facet and its sealing remain future design.

All slices are **additive and optional** (`facets` / `nova export-*`; no Run Capsule / Asset Spec / CLI
break), **record-only** (NovaFabric records/assembles/exports evidence — it never trains, serves,
orchestrates, adjudicates a rights request, runs a benchmark/SOC/DSAR-workflow, or optimizes an
outcome), **local-first**, and **Tier-A only** per [ADR-0024]. Regime text is version-pinned to what
was true at authoring (e.g. **SR 11-7 → SR 26-2** 2026-04-17; MiFID RTS-28 deleted, best-execution
retained; ICH E6(R3)). Excluded out-of-mission ideas are listed in the study's
`output/03_gap_analysis.md` boundary appendix.

---

## Fourth-100: Frontier Worlds — Physical, Scientific, Economic, Civic & Long-Horizon (2027-H2+ program, ADRs 0162–0171)

> **Status label:** every item below is **`future design`** or **`planned`** — design intent only,
> nothing implemented. A 2026-07 web sweep of the frontier *worlds* agentic systems are entering
> (physical action, machine commerce, autonomous science, decade-scale evidence, machine-checkable
> assurance, frontier-safety, cross-org federation, public accountability, insurance/liability, and
> organizational memory), filtered through NovaFabric's philosophy (local-first / evidence /
> record-only / Tier-A). Strictly *additive* to the 2026 core (NF-001..100), the 2027 frontier
> (NF-101..200), and the evidence ecosystem (NF-201..300) — zero feature or ID overlap (grep-verified,
> 100 contiguous IDs NF-301..400). The economic/civic/insurance packs (F2/F8/F9) are **evidence
> exporters** in the shipped `nova export-*` pattern (NF-090..094) — **not** a fintech / registry /
> insurance product (those are non-goals; regulations & markets are design input).

Design artifacts (internal, not published): study (register **NF-301..NF-400**; SoA/gap/PRD/architecture/eval/build outputs), roadmap
`architecture/fourth-100-feature-roadmap.md`, ADRs **0162–0171** + specs `spec/features/NF-3NN-….md`.
Sequenced into five waves **W16–W20** (continuing W1–W15):

| Wave | Clusters (ADRs) | Features | Status |
|---|---|---|---|
| **W16 — Physical & economic action** | F1 embodied/cyber-physical (0162) · F2 agentic commerce & settlement (0163) | NF-301–320 | future design — **ADRs accepted** (2026-07-13, /mska-approve) · **0162 P1+P2 experimental** (NF-301/302/303/310; P2 2026-09-24, v0.102.0: `nova embodied odd show`, `nova embodied trajectory verify`) |
| **W17 — Science & longevity** | F3 scientific reproducibility (0164) · F4 evidence longevity & preservation (0165) | NF-321–340 | future design — **ADRs accepted** (2026-07-13, /mska-approve) · **0164 P1+P2 experimental** (NF-321/323/324; P2 2026-09-24, v0.102.0: `nova science receipt`, `nova export-rocrate-science`) · **0165 P1+P2 experimental** (NF-331/332/335; P2 2026-09-24, v0.102.0: `nova migrate-format`) |
| **W18 — Assurance & safety** | F5 assurance cases & continuous cert (0166) · F6 runtime safety/frontier-safety-framework (0167) | NF-341–360 | future design — **ADRs accepted** (2026-07-13, /mska-approve) · **0167 P1+P2 experimental** (NF-351/352/353/357; P2 2026-09-24, v0.102.0: `nova safety control show`, `nova safety tripwire list`) |
| **W19 — Federation & the public** | F7 federation & cross-org trust (0168) · F8 public transparency & accountability (0169) | NF-361–380 | future design — **ADRs accepted** (2026-07-13, /mska-approve) |
| **W20 — Risk transfer & org memory** | F9 insurance/liability/actuarial (0170) · F10 persistent-knowledge & org-memory governance (0171) | NF-381–400 | future design — **ADRs accepted** (2026-07-13, /mska-approve) |

All slices are **additive and optional** (`facets` / `nova export-*`; no Run Capsule / Asset Spec / CLI
break), **record-only** (NovaFabric records/assembles/exports evidence — it never controls a robot,
drives, processes a payment, runs an experiment, certifies, enforces a safety guardrail, operates a
registry, underwrites/adjudicates a claim, or hosts a memory store), **local-first**, and **Tier-A only**
per [ADR-0024] (C2PA/ISO/UN/IEEE/ETSI/SPIFFE/SCITT/GSN/SACM/FIPS-204-205/OSCAL referenced by shape, never
vendored). Regime text is version-pinned to authoring (EU **AILD withdrawn** / **PLD 2024/2853** in force;
ISO **CG 40 47/48** GenAI GL exclusions live 1 Jan 2026; NIST **IR 8547** / CNSA 2.0 PQC timeline). F4
additionally holds a **never-break-the-original-seal-chain** invariant. Excluded out-of-mission ideas are
catalogued in the study's `output/03_gap_analysis.md` boundary appendix.

---

## Out of scope (forever)

See the internal non-goals record for the full list (published summary: [What NovaFabric is not](docs/architecture.md#what-novafabric-is-not)). Key exclusions:
- NovaFabric does not train, fine-tune, or serve models.
- NovaFabric does not replace your observability stack (Grafana, Prometheus, Jaeger).
- NovaFabric does not manage secrets at rest (use Vault, AWS Secrets Manager, etc.).
- NovaFabric does not run your CI/CD pipeline.
