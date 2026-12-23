# NovaFabric Tutorials

Plain-English guides for engineers at every level. Read in any order.

---

## Start here

| Tutorial | What you learn |
|---|---|
| [Why NovaFabric?](why-novafabric.md) | The problem it solves, with five concrete scenarios using real testbench workloads |
| [Prove a run to an auditor](prove-a-run-to-an-auditor.md) | The scenario the project exists for: capture and seal a run, archive it, then six months later verify it is unmodified, inspect it offline, and hand over an Evidence Bundle — with an explicit section on what it does *not* prove |
| [From an incident to verifiable evidence](incident-to-evidence.md) | Keep a captured run or an imported trace after an incident, replay what each record supports, and hand over signed Evidence Bundles (experimental) |
| [Getting Started](../getting-started.md) | The 15-minute first run: install, capture, validate, replay, diff, lineage, seal |
| [Feature tour](feature-tour.md) | Hands-on tour of every capability — proxies, all providers, LangChain, evidence bundles, knowledge graph, capture-level policy, GDPR erasure, dashboard reports, topology, compliance exports, the zero-token eval loop, intervention replay, the Accountability Spine (energy / ledger / safety case), incident tracking, plus the Langfuse-parity cohort: prompt lifecycle and labels, offline analytics (query / views / trends / pricing), sessions and the execution graph, and the team evaluation workflow |
| [EvidenceLab 5-minute demo](../../examples/evidence_lab/README.md#5-minute-demo) | Capture and seal an agent run that makes an unsafe decision, verify it against a pinned local CA, then watch the verifier refuse an edited copy; no API key, synthetic data |
| [5-minute black-box recorder demo](../../examples/blackbox_demo/README.md) | End-to-end demo: capture → validate → scan-secrets → replay → diff → lineage → verify; no live API key required |

---

## Go deeper

| Tutorial | What you learn |
|---|---|
| [How capture works](how-capture-works.md) | What HTTP is, what `requests` and `aiohttp` are, how monkey-patching intercepts LLM calls without code changes, the URL registry, all four capture modes |
| [Multi-agent capture](multi-agent-capture.md) | Same-process vs separate-process topologies, how to capture each, MCP sub-agents, the parent/child linking design (ADR-0039) |
| [Map evidence to your own control framework](map-evidence-to-your-control-framework.md) | Check recorded runs against any control catalog you write — an internal policy or a proprietary framework from your licensed copy — and read which controls the records support and which they do not |
| [Cluster scale — 1,000,000 agents](cluster-scale.md) | Where capsules live (always filesystem), why the current single-cluster design doesn't reach 1M agents, the self-contained rule, the four-layer architecture, the three hard problems (storage, lineage, identity), and the phased build plan |

---

## Compare and evaluate

| Tutorial | What you learn |
|---|---|
| [NovaFabric vs Langfuse](novafabric-vs-langfuse.md) | Where they overlap, where they differ, honest assessment of what each does better |
| [Use NovaFabric next to Langfuse](use-novafabric-with-langfuse.md) | Capture, verify and export one run over OTLP, with a local stand-in receiver (experimental) |

---

## Related docs

- [Concepts](../concepts.md) — capsule structure, capture hook mechanism, replay modes, lineage edge types
- [CLI reference](../cli-reference.md) — every `nova` command with flags and examples
- [User guide](../user-guide.md) — every shipped command, organized by workflow
- [Developer guide](../developer-guide.md) — local dev setup, extension points, contributing
- [ROADMAP.md](../../ROADMAP.md) — release sequencing v0.1 → v1.0
