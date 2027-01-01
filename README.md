<div align="center">

<img src="docs/assets/brand/novafabric-mark.svg" alt="NovaFabric logo" width="88">

# NovaFabric

**Replayable, verifiable evidence for AI agent runs.**

[![PyPI](https://img.shields.io/pypi/v/novafabric.svg)](https://pypi.org/project/novafabric/)
[![Python](https://img.shields.io/badge/python-3.12%2B-blue.svg)](https://www.python.org/)
[![CI](https://github.com/MSKazemi/novafabric/actions/workflows/ci.yml/badge.svg)](https://github.com/MSKazemi/novafabric/actions/workflows/ci.yml)
[![OpenSSF Scorecard](https://api.securityscorecards.dev/projects/github.com/MSKazemi/novafabric/badge)](https://scorecard.dev/viewer/?uri=github.com/MSKazemi/novafabric)
[![License](https://img.shields.io/badge/license-Apache%202.0-blue.svg)](LICENSE)
[![arXiv](https://img.shields.io/badge/arXiv-2609.12582-b31b1b.svg)](https://arxiv.org/abs/2609.12582)

[Website](https://novafabric.ai) · [Documentation](https://novafabric.ai/docs/) · [Quick start](#quick-start) · [Paper](https://arxiv.org/abs/2609.12582) · [Discussions](https://github.com/MSKazemi/novafabric/discussions)

</div>

---

**NovaFabric is open-source, self-hosted replay and evidence infrastructure for AI agents
and agentic systems.** It records each execution as a **Run Capsule**: a portable,
secret-scanned directory that you own. Capture needs no changes to your application
code. From a capsule you can **replay** the run, **diff** it against another run, trace
its **lineage**, and export a **signed Evidence Bundle** that an auditor can verify
without NovaFabric installed.

It runs on a laptop, and in Docker, on Kubernetes and on SLURM clusters through runners that
are experimental; online or air-gapped, with no accounts and no telemetry.

<p align="center">
  <img src="docs/assets/demo.svg" alt="Terminal demo: nova capture records an agent run into a portable capsule, nova validate checks it, nova replay reads it back in forensic mode with no network or API keys, a second capture runs the agent again, and nova diff shows what changed between the two capsules." width="700">
</p>

<p align="center">
  ▶ <a href="https://youtu.be/uQatmJIJI68"><b>Watch the 7-minute demo</b></a>: capture, seal, verify, and two tamper attempts caught and named.
</p>

## Why NovaFabric

Observability tells you how a system is behaving **right now**. NovaFabric answers a
different question: **can you prove, replay and compare a run weeks or months later?**
Its unit of value is not a row in someone else's database. It is a folder on your own
filesystem that you can archive, share, seal with your own key, and read with no
server running.

| Capability | What you get | Maturity |
|---|---|---|
| **Zero-code capture** | `nova capture <command>` records OpenAI, Anthropic, MCP and HTTP-client calls; transparent proxies (experimental) cover non-Python clients | works today (proxies experimental) |
| **Replay** | Mocked re-execution against recorded responses (and counterfactual `intervention`), plus capsule checks that execute nothing | works today (`intervention` experimental) |
| **Diff and CI gate** | Align two runs call by call; `--assert-no-regressions` fails the build on behavioural change | works today |
| **Lineage** | Provenance and blast-radius queries; OpenLineage and W3C PROV export | works today |
| **Signed evidence** | Signed Evidence Bundles whose digests and signatures anyone can check with standard tools; opt-in capsule seals (DSSE) with a Merkle log | works today (capsule seals experimental) |
| **Secret scanning** | Every capsule is scanned and carries a redaction proof; a capsule without one is invalid | works today |
| **Server mode, dashboard, cluster collector** | Multi-user REST API, OIDC/RBAC, web dashboard, HPC/Kubernetes collection | experimental |

## Quick start

### Install

```bash
pip install novafabric            # or: uv add novafabric
uv tool install novafabric        # or: pipx install novafabric — CLI only, isolated
```

For Light CLI, local dashboard, shared Team server, regulated controls or
experimental HPC/Factory collection, see the
[installation options and software stack](docs/installation.md) guide.

NovaFabric requires **Python 3.12+**. Capture, validate, replay and diff need no extras.
To try it without installing anything, open the repository in
[GitHub Codespaces](https://codespaces.new/MSKazemi/novafabric).

<details>
<summary><b>Optional extras</b></summary>

| To… | Install |
|---|---|
| Browse runs in a local dashboard (`nova serve`) | `pip install 'novafabric[serve]'` |
| Aggregate across runs (`nova query`) | `pip install 'novafabric[query]'` |
| Run multi-user server mode | `pip install 'novafabric[server]'` |
| Export compliance documents | `pip install 'novafabric[compliance]'` |
| Sign with Sigstore | `pip install 'novafabric[sigstore]'` |

Quote the argument: most shells treat `[` and `]` as glob characters.
`nova doctor --check-extras` reports which extras are installed and prints the command
for any that are missing.

</details>

### Capture, inspect, compare

```bash
# 1. Capture any command. No code changes.
nova capture python my_agent.py
# ✓ Capsule written: ~/.novafabric/capsules/01HXAY7M5JZ8R7K4P9DPBYK2WX

# 2. Validate it against the capsule schema; a missing redaction proof fails.
nova validate 01HXAY7M5JZ8R7K4P9DPBYK2WX

# 3. Check it read-only. Forensic mode runs nothing again: no network, no API keys.
nova replay 01HXAY7M5JZ8R7K4P9DPBYK2WX --mode forensic

# 4. Capture again and diff the two runs. Gate CI on behavioural change.
nova diff 01HXAY7M5JZ8R7K4P9DPBYK2WX 01HXB3K2T7QW9F0M4ZRC8DNV6P --assert-no-regressions

# 5. Trace lineage. Prints "No results" unless the run declared the assets it consumed.
nova lineage provenance 01HXAY7M5JZ8R7K4P9DPBYK2WX
```

Capsules are written on **success and on failure**: a crash is captured evidence, not
lost state. A replay writes a replay result (`replay_result.yaml`) under
`$NOVAFABRIC_HOME/replays/` (default `~/.novafabric/replays/`), and `mocked` and the experimental `intervention` also write a replay capsule
there, which you can `nova diff` against the original. Capsule checks write none. Replay
fidelity has not been independently evaluated.

<details>
<summary><b>What is inside a capsule</b></summary>

```
~/.novafabric/capsules/01HXAY7M5JZ8R7K4P9DPBYK2WX/
  capsule.yaml          ← run manifest (id, status, timing, refs)
  trace.jsonl           ← execution spans
  model-calls.jsonl     ← LLM API calls (OpenTelemetry GenAI semantic conventions)
  tool-calls.jsonl      ← tool invocations
  assets.jsonl          ← registry assets the run consumed
  lineage.jsonl         ← lineage edges emitted by this run
  env.lock              ← environment snapshot
  redaction-proof.json  ← what the secret scan checked and redacted
  replay.yaml           ← replay policy
  replayability.json    ← what a strict mocked replay would do (experimental)
  file-effects.json     ← Python workloads: files the run wrote, digests only
  inputs/               ← created empty (not populated by capture today)
  outputs/
    stdout.txt          ← only when the stream is non-empty
    stderr.txt
  .seal/                ← only when NovaSeal is configured (opt-in)
```

</details>

<details>
<summary><b>In-process capture with the SDK decorator</b></summary>

```python
from novafabric.sdk.agent import agent

@agent(name="research-agent", version="0.1.0", capsule_dir="capsules/")
def run():
    # OpenAI and Anthropic SDK calls, and httpx calls to known model hosts, are captured
    return client.chat.completions.create(...)

run()   # each call writes its own capsules/<run_id>/
```

Without `capsule_dir`, the decorator emits OpenTelemetry spans only and writes no capsule.

</details>

The [Getting Started guide](docs/getting-started.md) walks through the full path,
including signing and the asset registry.

## How it works

<p align="center">
  <img src="docs/assets/lifecycle.svg" alt="Animated diagram: your agent is captured with nova capture into a Run Capsule, a secret-scanned folder whose files appear one by one and which is optionally sealed; the capsule then feeds Replay, Diff, Lineage, and Verify and export." width="900">
</p>

**Capture.** `nova capture` injects a loader into the child process that hooks the
OpenAI, Anthropic and MCP SDKs and the `httpx`, `requests`, `aiohttp` and `urllib3`
clients. It classifies provider traffic (including AWS Bedrock) and records each call
with OpenTelemetry GenAI fields. Hooks for SDKs that are not installed are skipped.
Clients that are not written in Python (Claude Code, Cursor, Node or Go agents) are
captured by two transparent proxies, `nova api-proxy` and `nova mcp-proxy` (experimental). Third-party
hooks plug in through the `novafabric.hooks` entry-point group.

**Redaction is a precondition.** Before a capsule is finalized, NovaFabric
secret-scans the event streams, the manifest, `env.lock` and every file under `inputs/`
and `outputs/` (65 API-key and token rules, one of them for the password in a
`user:password@` URL and one for a value after a name such as `api_key=`; PII masking is a separate opt-in). Detected
values are redacted in place, and a hash-chained `redaction-proof.json` records what was
checked. The scanner matches **known key formats** and a few **names**: a capsule is *secret-scanned*, not
guaranteed secret-free. See [what the scan does not catch](docs/faq.md#what-does-the-secret-scan-not-catch).
A capsule holds the full prompts, replies and MCP tool arguments and results that capture
recorded, [at every capture level](docs/faq.md#does-a-lower-capture-level-keep-my-prompts-out-of-the-capsule)
(the FAQ names the client paths that keep less):
protect it as you would the conversation itself.

**Replay** has **two replay modes and three capsule checks**, all selected with
`nova replay --mode`. The replay modes re-run the workload; the capsule checks only read
the capsule.

| `--mode` | Group | What it does | Use for |
|---|---|---|---|
| `mocked` (default) | Replay mode | Re-runs a Python workload. Recorded OpenAI and Anthropic replies (Anthropic: experimental, tested mostly against a stand-in SDK) and MCP tool results are served from the capsule; experimentally also other model hosts (Ollama and AWS Bedrock `Converse` among them), `record.tool` functions and framework tools through the adapters. Anything else runs live ([what is and is not intercepted](docs/architecture/replay-modes.md#what-a-mocked-replay-and-a-re-run-reach)). Fails closed on an unmatched call on an intercepted surface | CI, regression testing |
| `intervention` *(experimental)* | Replay mode | Mocked replay after substituting one captured model or tool event (tools run live, so only a model substitution reaches the workload) | Counterfactual root-cause analysis |
| `forensic` | Capsule check | Read-only inspection. No subprocess, no network | Audit, post-incident review |
| `exact` | Capsule check | Checks whether the run is eligible for a byte-exact re-run, and why. Does not re-execute | Local, on-premises and compliance runs |
| `semantic` | Capsule check | Scores how similar the recorded responses are. Does not re-execute or call a model | Consistency checks |

NovaFabric does **not** claim exact replay of remote LLM calls. See the
[replay support matrix](docs/architecture/replay-modes.md#support-matrix).

**Evidence.** Sealing is opt-in and experimental. Once you configure a signing key, each capsule is
signed (DSSE, ECDSA P-256), entered in a tamper-evident Merkle log, and optionally
timestamped (RFC 3161). `nova verify` checks it offline. `nova export-evidence` builds a
signed Evidence Bundle: a ZIP whose file digests and signatures you can check with `sha256sum`
and an Ed25519 verifier, with no NovaFabric runtime. `nova verify` runs the full check, which
also finds added files; the capsule's own seal is a separate `nova verify` on `run-capsule/`
([what the bundle contains](docs/architecture/sealing-and-verification.md#what-is-in-the-bundle)).

**Architecture.** There are exactly two top-level formats, the Run Capsule and the
Evidence Bundle. The capsule is the source of truth; the lineage graph and the runs index
are derived from capsules and can be rebuilt. The asset registry (assets, eval results,
promotions, approvals) is **not**, and the server metadata database is only partly
rebuildable: back up both. Local mode uses SQLite and never needs a server. Server mode (experimental) is optional and additive.
It keeps its data in SQLite and a capsule directory; the opt-in Postgres backend allows more than
one worker on the same host but [does not hold that data today](docs/ops/server-deployment.md#what-is-stored-where). See the
[architecture overview](docs/architecture.md).

## When to use NovaFabric

**Use it to:**

- **Re-run a supported run later** against its recorded responses, or inspect any run, for
  regression debugging or incident forensics.
- **Gate CI on agent behaviour** with `nova diff --assert-no-regressions`.
- **Produce portable evidence** of what a run did, for governance and audit.
- **Capture without code changes**, in your own environment, including air-gapped ones.

**Look elsewhere if you need:**

- A fully managed, hosted observability dashboard with zero operations.
- Real-time, multi-user analytics and alerting as a turnkey product (server mode and the
  dashboard are experimental).
- A compliance *certification*. NovaFabric produces evidence that supports compliance
  workflows; it does not certify anything.
- A frozen on-disk format today. The capsule and bundle formats are pre-1.0: changes are
  additive and optional, and the v1.0 format freeze is a planned roadmap gate, not a current guarantee.

NovaFabric is framework-neutral: it records what LangGraph, AutoGen, CrewAI, DSPy or the
OpenAI Agents SDK do, and sits beside inference servers, never in the request path.

## How NovaFabric compares

| | **NovaFabric** | Self-hosted observability (Langfuse, Arize Phoenix) | Hosted SaaS (LangSmith, W&B, Helicone) |
|---|---|---|---|
| Deployment | Self-hosted CLI, server optional, **no account** | Self-hosted server; Langfuse also runs a managed cloud | Managed cloud by default; some offer self-hosting |
| Primary artifact | Portable evidence **capsule** (a folder) | not verified | not verified |
| Where data lives | **On your machine** | Your server (or Langfuse Cloud) | Vendor cloud unless self-hosted |
| Replay of a run | **Two replay modes**, plus three capsule checks | not verified | LangSmith opens a traced LLM run in its Playground; replay against recorded replies not verified |
| Run-to-run structural diff | **Yes** | not verified | not verified |
| Cryptographic provenance | **Yes**, opt-in: in-toto DSSE, Sigstore, RFC 3161 (seals experimental) | not verified | not verified |
| Capture without code changes | **Yes**: SDK, wire-level, proxy (experimental) | not verified | not verified |
| NovaFabric itself works offline | **Yes** | Runs on your infrastructure; fully air-gapped use not verified | not verified |

*Not verified* means we have not checked it against the vendor's documentation, not that the tool
lacks it. Sources and dates are in the [full comparison](docs/comparison.md).

The two categories are complementary. Observability platforms are stronger at live
cost and token analytics, alerting and prompt experimentation. NovaFabric emits
OpenTelemetry GenAI spans and OpenLineage events, so it can feed an existing stack
while keeping portable capsules for replay and audit. The full comparison also says where
NovaFabric loses.

**Standards used:** [OpenTelemetry GenAI](https://opentelemetry.io/docs/specs/semconv/gen-ai/) ·
[MCP](https://modelcontextprotocol.io/) · [OpenLineage](https://openlineage.io/) ·
[in-toto](https://in-toto.io/) · [SLSA](https://slsa.dev/) · Sigstore ·
[RFC 3161](https://www.rfc-editor.org/rfc/rfc3161) · JSON Schema 2020-12 · OPA/Rego ·
W3C PROV · C2PA (experimental). Each claim is listed, with how to check it, in
[Standards and specifications](docs/standards-conformance.md).

## Status

**Beta: v0.129.0.**

- **Usable today:** local capture, replay, diff, lineage (SQLite), signed
  Evidence Bundles, secret scanning and redaction, the asset registry, policy and approval gates,
  and the standard evaluation suites.
- **Experimental:** capsule sealing (NovaSeal), the proxies, the Docker, Kubernetes and SLURM
  runners, server mode, the cluster-scale collector, the object capsule store,
  the dashboard, the at-scale lineage backends, and the feature cohorts shipped since
  v0.59.

The Run Capsule and Evidence Bundle formats are **not frozen** until the v1.0 schema
freeze; changes until then are additive. The [Roadmap](ROADMAP.md) gives per-feature
maturity labels, and the [Changelog](CHANGELOG.md) and [release notes](docs/releases/)
record what shipped when.

## FAQ

**Does NovaFabric send my data anywhere?**
Not unless you configure it to. Data stays on your machine in local mode, or on your own
server in server mode. There are no accounts and no telemetry, and NovaFabric itself needs
no network; `capture` and `mocked` replay run your workload, which may. Features you set
up, such as a timestamp authority or an export destination, send what they need to send.

**Do I have to change my code?**
No. `nova capture <command>` wraps any command. Non-Python clients are captured through
`nova api-proxy` and `nova mcp-proxy`.

**Is it free?**
Yes. NovaFabric is licensed under Apache-2.0, with no paid tier and no hosted service
required.

**Is it production-ready?**
The local toolkit is beta and usable today. Server mode, the dashboard and the cluster
components are experimental. See [Status](#status).

More answers, covering evaluation, troubleshooting and trust, are in the [FAQ](docs/faq.md).

## Documentation

| If you want to… | Read |
|---|---|
| Get started | [Getting Started](docs/getting-started.md) · [Concepts](docs/concepts.md) · [Tutorials](docs/tutorials/README.md) |
| See what it can do | [Capabilities](docs/capabilities.md): every command, its dashboard panel, HTTP route and Python entry point |
| Look up a command or API | [CLI reference](docs/cli-reference.md) · [Python API](docs/python-api.md) · [REST API](docs/api-reference.md) |
| Evaluate NovaFabric for a team | [For platform teams](docs/for-platform-teams.md) · [Support policy](docs/support-policy.md) · [Security policy](SECURITY.md) |
| Run it in production | [Operator guide](docs/operator-guide.md) · [Server deployment](docs/ops/server-deployment.md) · [Air-gapped install](docs/ops/air-gapped-install.md) |
| Make research reproducible | [For researchers](docs/for-researchers.md) · [Benchmarks](docs/benchmarks.md) |
| Support audit and compliance work | [Assurance cases](docs/assurance-cases.md) · [Trust surfaces](docs/trust-surfaces.md) · [Standards](docs/standards-conformance.md) |
| Understand the design | [Architecture](docs/architecture.md) · [Architecture decisions](docs/decisions.md) |
| Capture CI jobs | [GitHub Action](.github/actions/capture/README.md) |
| Write or speak about the project | [Press kit](docs/press-kit.md) |

## Contributing

Contributions are welcome. [CONTRIBUTING.md](CONTRIBUTING.md) takes you from clone to
pull request, and every [good first issue](https://github.com/MSKazemi/novafabric/labels/good%20first%20issue)
names the files involved and a definition of done.

```bash
git clone https://github.com/MSKazemi/novafabric.git && cd novafabric
uv sync --all-extras          # all extras are required for the full test suite
make test-fast                # parallel, no Docker required
make lint typecheck check-links
```

A [devcontainer](.devcontainer/devcontainer.json) is included for Codespaces and VS Code.

- **Translations.** The documentation is currently available in English only.
  Translations are credited exactly like code; the [translation guide](docs/i18n/README.md)
  explains what to translate, and [issue #73](https://github.com/MSKazemi/novafabric/issues/73)
  coordinates languages.
- **Design changes** follow the [RFC process](docs/governance/rfc-process.md).
- **Coding agents** should read [AGENTS.md](AGENTS.md).
- **Questions and show-and-tell** go to [GitHub Discussions](https://github.com/MSKazemi/novafabric/discussions).

See also: [Governance](GOVERNANCE.md) · [Contributors](CONTRIBUTORS.md) ·
[Adopters](ADOPTERS.md) · [Support](SUPPORT.md).

If NovaFabric is useful to you, a ⭐ helps others find it.

## Citation

If you use NovaFabric in research or tooling, please cite the paper,
[arXiv:2609.12582](https://arxiv.org/abs/2609.12582). Citation metadata is in
[`CITATION.cff`](CITATION.cff).

There is also a companion technical report with no new experiments,
[*NovaFabric: A Black-Box Recorder for AI Agents with Sealed, Replayable, Diffable and Auditable Runs*](https://arxiv.org/abs/2610.34594)
(arXiv:2610.34594, 2026). It describes the architecture of NovaFabric v0.107.0; for
measured results, cite the paper above.

```bibtex
@misc{seyedkazemi2026novafabric,
  author        = {Seyedkazemi Ardebili, Mohsen},
  title         = {{NovaFabric}: Tamper-Evident, Replayable Evidence for Autonomous {AI} Agent Runs},
  year          = {2026},
  eprint        = {2609.12582},
  archivePrefix = {arXiv},
  primaryClass  = {cs.CR},
  url           = {https://arxiv.org/abs/2609.12582}
}
```

To cite a specific software release:

```bibtex
@software{novafabric,
  author  = {Seyedkazemi Ardebili, Mohsen},
  title   = {{NovaFabric}: replayable, verifiable execution evidence for {AI} agents},
  url     = {https://github.com/MSKazemi/novafabric},
  version = {0.129.0},
  license = {Apache-2.0}
}
```

## License

NovaFabric is licensed under the [Apache License 2.0](LICENSE).

Created and maintained by [Mohsen Seyedkazemi Ardebili](https://github.com/MSKazemi),
AI Platform & Agentic Systems Engineer and independent consultant.

<!-- legal-notice: start -->
### Legal notice and responsible use

The materials in this repository are made available without warranties to the extent permitted by applicable law. **Please read the [Disclaimer and Responsible-Use Notice](DISCLAIMER.md)** before relying on or deploying them. This notice does not change any existing software license or limit rights that cannot legally be waived.
<!-- legal-notice: end -->

<!-- risk-guidance: start -->
### Operational safety and limitations

Before connecting accounts, running automation, relying on consequential outputs, or using production systems, review [project-specific safety risks and pre-deployment checks](SAFETY.md). The checklist describes precautions to **verify**, not a certification that the software currently enforces every safeguard.
<!-- risk-guidance: end -->

<!-- mcp-name: io.github.MSKazemi/novafabric -->
