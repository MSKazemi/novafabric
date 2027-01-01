# NovaFabric Documentation

NovaFabric turns any command — a training script, an AI agent, a notebook cell —
into a **Run Capsule**: a structured, secret-scanned, self-contained record of
what capture observed about that execution. Capsules can be validated, replayed,
diffed, sealed, and traced through a lineage graph, **without modifying the code
you run**.

NovaFabric is *replay and evidence infrastructure for AI agents*: tracing tells you what
happened; NovaFabric lets you check whether a past run can be **replayed**,
**compare** it with another, and **verify** a sealed record of it. Everything runs inside your own infrastructure —
laptop to cluster, online or air-gapped — with no accounts and no telemetry.

<p align="center">
  <img src="assets/demo.svg" alt="Animated terminal demo: nova capture records an agent run into a portable capsule, nova validate checks it, nova replay reads it back in forensic mode with no network or API keys, and nova diff shows what changed between the two runs." width="700">
</p>

## ▶ Watch it end to end (7 minutes)

<p align="center">
  <a href="https://youtu.be/uQatmJIJI68">
    <img src="https://img.youtube.com/vi/uQatmJIJI68/maxresdefault.jpg" alt="Watch the NovaFabric demo on YouTube: I tried to forge my AI agent's evidence — it caught me" width="700">
  </a>
</p>

[*I tried to forge my AI agent's evidence — it caught me*](https://youtu.be/uQatmJIJI68)
— capture, seal, `nova verify`, two tamper attempts caught and named, then the
same run in the dashboard. English captions included. Narration is a synthetic
voice generated locally with Piper (MIT); the terminal output is verbatim from
the live run, re-rendered on screen for legibility.

---

This page is the documentation map. Each linked document states clearly whether a
feature is **works today**, **experimental**, or **planned / future design** —
the [Concepts](concepts.md) page and the [ROADMAP](../ROADMAP.md) are the
authoritative picture of what is and is not shipped.

> **New here?** Read the [Getting Started guide](getting-started.md) first
> (about 15 minutes), then pick a path from the reading paths below.

---

## What you will find here

The docs are organized by intent, following the four canonical documentation
modes:

| If you want to… | Go to |
|---|---|
| **Get running fast** | [Start here](#start-here) — install, first capture, first replay |
| **Understand the ideas** | [Learn (tutorials)](#learn-tutorials) — how capture, replay, and lineage actually work |
| **Do a specific task** | [Use (guides)](#use-guides) — day-to-day workflows and operations |
| **Look up an exact detail** | [Reference](#reference) — every command, flag, endpoint, and format |
| **Build on top of it** | [Extend](#extend) — plugins and extension points |

The five primitives that everything below is built from — **Asset Registry**,
**Run Capsule**, **Replay**, **Lineage**, and **Evidence Bundle** — are defined
in [Concepts](concepts.md). Two journeys branch from the Run Capsule:
**Capture → Replay → Diff** (developer) and **Capture → Seal → Verify → Audit**
(trust; sealing is opt-in).

---

## Start here

| Document | What it is |
|---|---|
| [Getting Started](getting-started.md) | Install → capture → validate → replay → diff → lineage → seal, in about 15 minutes |
| [Installation options and software stack](installation.md) | Compare Light, Desktop, Team, Enterprise and Factory; exact package extras, storage, databases, components and maturity |
| [Prove a run to an auditor](tutorials/prove-a-run-to-an-auditor.md) | End-to-end: capture, seal, archive, then verify and replay it six months later — including what it does *not* prove |
| [Why NovaFabric?](tutorials/why-novafabric.md) | Plain-English value guide with five concrete scenarios |
| [Feature tour](tutorials/feature-tour.md) | Hands-on tour of every capability, with real commands and output |
| [EvidenceLab 5-minute demo](../examples/evidence_lab/README.md#5-minute-demo) | An agent makes an unsafe decision; the sealed capture of it still verifies, and an edited copy is refused. No API key, synthetic data |
| [Black-box recorder demo](../examples/blackbox_demo/README.md) | End-to-end demo (capture → validate → scan-secrets → replay → diff → lineage → verify) — no live API key required |

## Learn (tutorials)

Learning-oriented, read in any order. Full index: [tutorials/README.md](tutorials/README.md).

| Document | What you learn |
|---|---|
| [How capture works](tutorials/how-capture-works.md) | How NovaFabric intercepts LLM calls at the HTTP layer, the URL registry, and all capture modes |
| [Multi-agent capture](tutorials/multi-agent-capture.md) | Same-process vs separate-process topologies, MCP sub-agents, parent/child linking |
| [Cluster scale — 1,000,000 agents](tutorials/cluster-scale.md) | Where the shipped single-cluster design ends and the cluster-scale *design intent* begins |
| [Architecture, as built](architecture/README.md) | Illustrated deep dives — pipeline, capsule anatomy, sealing, replay modes, lineage, deployment topologies, OTLP ingest, the `nova serve` request path, encryption at rest, the server data plane — with animated diagrams, code-path citations, and an offline [interactive explainer](architecture/explainer.html) |
| [NovaFabric vs Langfuse](tutorials/novafabric-vs-langfuse.md) | Honest comparison: monitoring vs reproducibility, and why they are complementary |
| [Use NovaFabric next to Langfuse](tutorials/use-novafabric-with-langfuse.md) | Capture, verify and export one run's call metadata over OTLP with no paid tokens (experimental; uses a local stand-in receiver) |

## Use (guides)

Task- and workflow-oriented references for day-to-day use.

| Document | Audience |
|---|---|
| [User guide](user-guide.md) | Every shipped `nova` command, organized by workflow — including a summary of what shipped `experimental` in v0.59 |
| [Operator guide](operator-guide.md) | Deploying on shared infrastructure — local, Docker, Kubernetes, SLURM |
| [Dashboard](dashboard.md) | The local web dashboard (`nova serve --experimental`) — capabilities and limits |
| [Warm capture daemon](warm-capture-daemon.md) | Removing per-run cold-start cost for fleets, HPC job arrays, and CI farms (experimental, Linux only) |
| [Security & Provenance Knowledge Graph](security-knowledge-graph.md) | `nova kg` (experimental) — anomaly detection, attack-path, and blast-radius over a capsule's lineage |
| [Trust surfaces](trust-surfaces.md) | `nova merkle-tree`, `nova trust-radar`, `nova redaction-xray`, `nova passport` (experimental) — human-readable projections of a capsule's trust evidence |
| [Drift detection](drift-gate.md) | `nova drift` (experimental) — collects samples from sealed capsules, then offline two-sample drift, silent-failure flags, root-cause correlation and behavioral fingerprints over them |
| [Assurance cases](assurance-cases.md) | `nova assure-case` / `nova assure-coverage` (experimental) — machine-checkable argument graphs bound to sealed evidence |
| [Check an Evidence Bundle without NovaFabric](verify-a-bundle-with-stock-tools.md) | Copyable commands for a recipient: `sha256sum`, OpenSSL 3 and a short standard-library script, with what each step finds and misses |
| [Verifier challenge cases](verifier-challenge-cases.md) | Self-run test cases that alter a valid capsule and Evidence Bundle and require the verifiers to refuse them, with what they do not prove |
| [Frontier-safety evidence](frontier-safety.md) | `nova safety control show` / `nova safety tripwire list` (experimental) — external AI-control decisions and fired framework tripwires, recorded by reference, never enforced |
| [Human-oversight evidence](human-oversight.md) | `nova hitl thread` / `context` / `override` / `rationale` (experimental) — what a human was shown when deciding, their overrides, and the agent's surfaced rationale, digest-only and record-only |
| [Veritas Acta receipts](acta-receipts.md) | Library API (experimental) that signs a reference to an Evidence Bundle in an IETF Internet-Draft receipt format, and what it is not |
| [AI gateway receipts](gateway-receipts.md) | Experimental receipts, stored in the run capsule, of the configured gateway route, the reported provider and model, and the source of each usage and cost number |
| [For researchers](for-researchers.md) | Using NovaFabric for a reproducible, reviewable, citable paper artifact — and what it does not solve |
| [Standards and specifications](standards-conformance.md) | Every specification implemented, how to verify each claim, and what is explicitly **not** claimed |
| [AIUC-1 evidence crosswalk](aiuc-1-evidence-crosswalk.md) | Which NovaFabric records may be relevant to which AIUC-1 control IDs, how direct each one is and what it leaves out, plus an IDs-only catalog you fill in from your licensed copy and check with `nova audit map` |
| [Developer guide](developer-guide.md) | Local dev setup, extension points, adding asset types and commands |

## Reference

Look up an exact detail — commands, flags, endpoints, and on-disk formats.

| Document | What it covers |
|---|---|
| [Concepts](concepts.md) | Capsule format, capture hooks, replay modes, lineage edges — the mental model and the five primitives |
| [Glossary](glossary.md) | Every product term in one or two sentences, with its maturity label and the page that explains it |
| [What NovaFabric can do](capabilities.md) | Every `nova` command with its maturity, dashboard panel, HTTP route and Python entry point, and the server operations that have no command (generated) |
| [CLI reference](cli-reference.md) | Exhaustive flag/option/example reference for every `nova` command, including the v0.59 experimental groups (`prompt`, `label`, `session`, `query`/`view`/`trend`, `annotate`, `score`, `retention`, `events`, `experiment`, `graph`, `pricing`, …) |
| [Python API](python-api.md) | Programmatic API: `@agent` decorator, `CaptureOrchestrator`, Replay, Lineage, Registry, `novafabric.scores.submit` |
| [REST API reference](api-reference.md) | The `nova serve` FastAPI route table — endpoints, methods, and auth |
| [Collector reference](collector-reference.md) | The Go collector-tier binaries (`novafabric-spool-forwarder`, `novafabric-collector`, `novafabric-verifier`), `libnovaspool` and the OCB config: flags, environment, exit codes, files, maturity |

## NovaSeal (cryptographic sealing — regulated environments)

Sealing binds a capsule to a signature, and — where available — a trusted
timestamp and an append-only log, so an auditor can verify offline that a capsule
is unmodified since signing. Check each page's status header for what is
implemented versus design intent.

| Document | What it covers |
|---|---|
| [Configuration](novaseal-configuration.md) | Config file, profiles (local / AWS KMS / Azure KV / GCP KMS), Merkle log, discovery order |
| [Key management](novaseal-key-management.md) | Key lifecycle: generation, rotation, compromise recovery, HSM options |
| [API stability](novaseal-stability.md) | Stability guarantee, versioning policy, breaking-change definition |

## Operations

| Document | What it covers |
|---|---|
| [Server deployment](ops/server-deployment.md) | Deployment scenarios from local SQLite to Postgres and Kubernetes |
| [Deployment matrix](ops/deployment-matrix.md) | Every deployment path side by side: maturity, OS/Python, services, storage, auth, TLS, backup, upgrade, what CI actually runs for it, versions CI pins or tests, published artifacts per OS/arch, cloud status, known gaps, documented resource sizing |
| [Infrastructure as code](ops/infrastructure-as-code.md) | OpenTofu templates for one server host: a provider-neutral cloud-init module and thin AWS/GCP examples, validated offline (experimental, never applied) |
| [NovaFabric on AWS EC2](ops/aws-ec2.md) | One instance: Session Manager access, the Compose release bundle, TLS, storage, audit checks, cost estimate and teardown record (experimental, not verified on AWS) |
| [Server admin guide](ops/server-admin-guide.md) | Operating `nova server` in production — auth, tokens, RBAC, quotas, observability endpoints |
| [Backup & restore runbook](ops/backup-restore.md) | `nova backup` / `nova restore`, verification, DR procedure (works today + planned sections) |
| [Sizing guide](ops/sizing-guide.md) | Capacity planning — storage growth drivers, SQLite vs Postgres, rough sizing tables (estimates), single-writer limits |
| [Update pre-check evidence](ops/upgrade-precheck-evidence.md) | Python API (experimental) that records pre-check advice, the human decision and the observed cluster outcome as separate facts |
| [Upgrade guide](ops/upgrade-guide.md) | Version-to-version upgrades — expand-contract N/N+1 rule, Alembic dual-track, migrations, downgrade honesty |
| [Incident runbook](ops/incident-runbook.md) | On-call symptom → diagnosis → action tables — probes, auth lockout, 429s, WORM/disk, index drift, seal failures |
| [Troubleshooting](ops/troubleshooting.md) | Local install and `nova serve`: symptom → `nova doctor` / check → fix for an unreachable server, a rejected token, Postgres DSN errors, missing extras and a missing NovaSeal key; what a support bundle holds and what to review before sharing it |
| [Air-gapped install](ops/air-gapped-install.md) | Offline deployment — wheel mirroring, offline ed25519 tokens, no-phone-home guarantee, private-endpoint configuration |
| [Offline browser verifier](browser-verifier/README.md) | **Experimental.** One static page that checks an Evidence Bundle with no install and no network; what it checks, what it does not, and its threat model |
| [Monitoring & self-observability](ops/monitoring.md) | Prometheus `/metrics`, `/livez` vs `/readyz`, `/v0/version`, opt-in self-tracing (experimental) |
| [Quotas & rate limits](ops/quotas-and-rate-limits.md) | API token-bucket rate limiting (429 contract) + warn-then-reject storage quotas (experimental, off by default) |
| [Encryption at rest](ops/encryption-at-rest.md) | Opt-in envelope encryption for the object capsule store library, not for `nova server`'s S3 capsule store — KMS-wrapped DEKs, crypto-shred (experimental, never the default) |
| [Data residency](ops/data-residency.md) | Jurisdiction-aware capsule placement — fail-closed routing to the backend you register for each jurisdiction + the deny-by-default cross-border read gate (experimental), and what each does not prove about physical location |
| [Cluster-scale migration](ops/cluster-scale-migration.md) | Migrating from SQLite + filesystem toward Postgres + object storage + graph DB |
| [Synthetic workload & oracle](ops/synthetic-workload.md) | Seeded synthetic capsule/event/lineage workload written through the public SDK, checked by an independent oracle; PR-CI and nightly wiring, report format, honest limits (experimental) |
| [Operator playbook (v0.126.0)](ops/playbook.md) | Numbered checklists from install to recovery: find your version, verify the PyPI wheel, image and chart (hashes, attestations, cosign identity), smoke-test in an isolated home, install single-host Docker Compose from the release tag (bootstrap, preflight, health), back up, restore, upgrade, roll back, and the common failures, each with its maturity label |
| [Lineage store migration](lineage/migration-guide.md) | Migrating the lineage store from SQLite to KuzuDB |

## Decide (evaluating NovaFabric)

| Document | What it covers |
|---|---|
| [For platform teams](for-platform-teams.md) | The evaluation page — licence, maturity, supply chain, operating it, the risks we would raise if we were you, and how to run a real evaluation in an afternoon |
| [For researchers](for-researchers.md) | Making a paper artifact reproducible, reviewable and citable — and what this does *not* solve |
| [How NovaFabric compares](comparison.md) | Honest comparison against observability and experiment-tracking tools, **including where NovaFabric loses** |
| [FAQ — the longer answers](faq.md) | Evaluating, using, troubleshooting, trust and security, and contributing |
| [Adopters](../ADOPTERS.md) | Who uses NovaFabric and for what — and how to add yourself |
| [Press & media kit](press-kit.md) | Logos, palette, and approved boilerplate for writing or speaking about NovaFabric |

## Integrate

| Document | What it covers |
|---|---|
| [Integrations index](integrations/README.md) | The front door for "how do I run this alongside X" — and an honest list of what has no guide yet |
| [GitHub Actions](integrations/github-actions.md) | Capturing a CI step as a capsule and uploading it as a build artifact (inputs, outputs, and what happens when the step fails) |
| [Hugging Face](integrations/huggingface.md) | **Experimental, new in v0.109.0.** `smolagents` capture, Inference Providers capture, Hub revision receipts and evaluation receipts, with exactly what each does not record |
| [TypeScript agents: Vercel AI SDK](integrations/typescript-ai-sdk.md) | **Experimental.** AI SDK 7.1.18 telemetry imported through OTLP ingest, with a supported and not-supported matrix |
| [MCP evidence server](integrations/mcp-evidence-server.md) | **Experimental, new in v0.110.0.** A read-only stdio MCP server that lists, summarizes and verifies local capsules offline |
| [MCP client setup](integrations/mcp-client-setup.md) | **Experimental, new in v0.110.0.** Connecting Claude Code and other stdio clients to the evidence server, with what was verified per client, an offline sealed-versus-tampered check and troubleshooting |
| [MCP Registry submission checklist](integrations/mcp-registry-checklist.md) | **Planned.** What must be true before the evidence server is listed in a registry; not submitted |

## Extend

| Document | What it covers |
|---|---|
| [Writing a hook plugin](integrations/writing-a-hook-plugin.md) | Authoring a third-party capture-hook plugin (entry-point discovery, install contract) |
| [Translating NovaFabric](i18n/README.md) | What to translate, what to leave in English, and how translations are kept honest about staleness |

## Releases

- [Release process](release-process.md) — how a release is cut (quality gates, version bump, tag)
- [Release manifest](release-manifest.md) — format versions 1 and 2 are stable; the scripts and the release check are **experimental**. In releases since v0.110.0: an offline script that lists every release artifact with its size and SHA-256 and checks a download against it
- [CI workflows](ci.md) — every GitHub Actions workflow: trigger, jobs, what it gates, timeouts, permissions, and open findings
- [Support policy](support-policy.md) — which versions get fixes, for how long, and what an upgrade promises
- [Performance SLO catalog](slo.md) — every published performance number, labelled `gated` / `measured` / `target` (generated)
- [Release notes](releases/) — per-version notes from v0.1.0 onward

---

## Reading paths

Not sure where to start? Follow the path that matches your goal.

- **"I just want to see it work."**
  [Getting Started](getting-started.md) → [EvidenceLab 5-minute demo](../examples/evidence_lab/README.md#5-minute-demo) → [Black-box recorder demo](../examples/blackbox_demo/README.md) → [Feature tour](tutorials/feature-tour.md).

- **"I want to understand how it captures without touching my code."**
  [How capture works](tutorials/how-capture-works.md) → [Concepts](concepts.md) → [Multi-agent capture](tutorials/multi-agent-capture.md).

- **"I need a CI regression gate."**
  [Getting Started](getting-started.md) → [User guide](user-guide.md) (`nova diff --assert-no-regressions`) → [CLI reference](cli-reference.md).

- **"I'm deploying this for a team / on a cluster."**
  [Operator guide](operator-guide.md) → [Server deployment](ops/server-deployment.md) → [Warm capture daemon](warm-capture-daemon.md).

- **"I care about audit and compliance evidence."**
  [Concepts](concepts.md) (Evidence Bundle) → [NovaSeal configuration](novaseal-configuration.md) → [Security & Provenance Knowledge Graph](security-knowledge-graph.md).

- **"I want to extend or integrate it."**
  [Developer guide](developer-guide.md) → [Python API](python-api.md) → [Writing a hook plugin](integrations/writing-a-hook-plugin.md).

- **"I'm coming from an LLM-observability platform (prompts, scores, sessions, analytics)."**
  [NovaFabric vs Langfuse](tutorials/novafabric-vs-langfuse.md) → [User guide](user-guide.md#what-shipped-experimental-in-v059) (the v0.59 experimental cohort: prompt versioning, sessions, offline analytics, annotation queues) → [CLI reference](cli-reference.md). All of these surfaces are **experimental**.

---

## Conventions

- **Filenames** use lowercase `kebab-case` (e.g. `getting-started.md`).
- **Honesty labels.** Every doc marks future-facing features as *experimental*,
  *planned*, or *future design* — never as shipped. Read each page's status
  header, and treat the [ROADMAP](../ROADMAP.md) as the source of truth for what
  is implemented. NovaFabric produces evidence that *supports* compliance
  workflows; it does not certify or guarantee compliance with any regulation.
- **Two top-level formats only.** Everything reduces to the **Run Capsule** and
  the **Evidence Bundle**. Event envelopes, lineage edges, env locks, redaction
  proofs, and attestations all live *inside* those two formats.
- **Default storage paths.** The CLI `nova capture` writes capsules under
  `~/.novafabric/capsules/`, and `nova serve` browses that same directory
  (`$NOVAFABRIC_CAPSULE_DIR` / `$NOVAFABRIC_HOME/capsules`) unless `--capsule-dir`
  is given. The Python `CaptureOrchestrator` and the `nova api-proxy` /
  `nova mcp-proxy` commands default to a project-local `./.novafabric/runs/`; the framework adapters write the same
  directory, or `$NOVAFABRIC_HOME/runs/` when `NOVAFABRIC_HOME` is set. Both are
  correct in their respective contexts. A capsule path works with every command; since
  v0.105.0 a bare run id is also found in the adapter/SDK directories (see
  [cli-reference.md](cli-reference.md) §Framework Adapters).

---

## Next steps

- Brand new? Start with [Getting Started](getting-started.md).
- Want the mental model before the commands? Read [Concepts](concepts.md).
- Evaluating against another tool? Read [NovaFabric vs Langfuse](tutorials/novafabric-vs-langfuse.md).
- Ready to build on it? Head to the [Developer guide](developer-guide.md).

This `docs/` tree is the **user-facing** documentation. Internal design notes,
ADRs, strategy, and research are maintained internally by the maintainers and are
not part of the public documentation set; [Decisions](decisions.md) is the public
index of ADRs.
