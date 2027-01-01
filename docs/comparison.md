# How NovaFabric compares

An honest comparison, **including where NovaFabric loses**. If a tool below is a
better fit for what you are doing, use it — a wrong recommendation costs you days
and costs this project the only currency it has.

The short version: most tools in this space answer *"how is my system performing
right now?"* NovaFabric answers *"can I prove, replay, and compare a run that
happened three months ago?"* Those are different questions, and it is completely
reasonable to need both.

---

## At a glance

| | **NovaFabric** | Self-hosted observability (Langfuse, Arize Phoenix) | Hosted SaaS (LangSmith, W&B Weave, Helicone) | Experiment tracking and AI platforms (MLflow, DVC) |
|---|---|---|---|---|
| Deployment | Self-hosted CLI, server optional, **no account** | Self-hosted server; self-hosted Langfuse v3 needs Postgres, ClickHouse, Redis/Valkey and S3-compatible storage [1]. Langfuse also runs a managed cloud [1]; Phoenix runs locally with `phoenix serve` [2] | Managed cloud by default. LangSmith self-hosting is an Enterprise-plan add-on [3]; Helicone can be self-hosted [4]; W&B lists a Dedicated Cloud option [5] | MLflow: self-hosted on your own infrastructure [9]; DVC: not verified |
| Primary artifact | Portable evidence **capsule** — a folder | not verified | not verified | MLflow: runs and traces on a tracking server [9]; DVC: not verified |
| Where your data lives | **Your machine** | Your server (or Langfuse Cloud) [1] | Vendor cloud unless self-hosted [3][4] | MLflow: your infrastructure when self-hosted [9]; DVC: not verified |
| Replay a past run | **✓** recorded model replies on supported surfaces, recorded results for some tool seams (other tools run live) + 3 inspection modes | not verified | LangSmith opens a traced LLM run in its Playground [6]; replay against recorded replies not verified | not verified |
| Run-to-run structural diff | **✓** | not verified | not verified | not verified |
| Cryptographic signing / provenance | **✓** signed Evidence Bundles; opt-in and experimental: DSSE capsule seal, Sigstore, RFC 3161 | not verified | not verified | not verified |
| Capture with no code changes | **✓** hooks, wire-level, proxy | not verified | not verified | MLflow: one-line automatic tracing per supported library, added to your code [9]; DVC: not verified |
| NovaFabric itself works offline / air-gapped | **✓** | Self-hosted deployments run on your infrastructure [1][2]; fully air-gapped operation not verified | not verified | not verified |
| Real-time dashboards & alerting | ✗ **weak** (an experimental local dashboard; opt-in lifecycle webhooks and drift alerts, experimental; no live metric monitoring) | Langfuse documents metric alerts to Slack, PagerDuty and webhooks [7] | not verified | not verified |
| Hosted multi-user convenience | ✗ **none** | Langfuse Cloud [1] | ✓ managed by default [3] | not verified |
| Prompt playground / A-B testing | ✗ no playground; local, record-only A/B attribution (`nova experiment`, `--variant`; experimental) | Langfuse has a prompt playground and prompt management [8] | LangSmith has a Playground [6] | MLflow has a prompt registry, an LLM playground and prompt A/B testing [10]; DVC: not verified |
| Maturity | **beta, pre-1.0, small** | not verified | not verified | not verified |

Competitor cells cite the vendor's own documentation, read on 2026-11-27 (MLflow: 2026-12-23); a cell marked
*not verified* is one we have not checked against it, so check it yourself. Products change
faster than this page:
[1] [Langfuse self-hosting](https://langfuse.com/self-hosting) ·
[2] [Phoenix terminal deployment](https://arize.com/docs/phoenix/self-hosting/deployment-options/terminal) ·
[3] [LangSmith self-hosted](https://docs.langchain.com/langsmith/self-hosted) ·
[4] [Helicone self-host](https://docs.helicone.ai/getting-started/self-host) ·
[5] [W&B deployment options](https://wandb.ai/site/for-enterprise/deployment-options) ·
[6] [LangSmith: log LLM traces](https://docs.langchain.com/langsmith/log-llm-trace) ·
[7] [Langfuse alerts](https://langfuse.com/docs/metrics/features/alerts) ·
[8] [Langfuse playground](https://langfuse.com/docs/prompt-management/features/playground) ·
[9] [MLflow Tracing](https://mlflow.org/docs/latest/genai/tracing/) ·
[10] [MLflow Prompt Registry](https://mlflow.org/docs/latest/genai/prompt-registry/).

---

## Where NovaFabric is genuinely the wrong choice

Use something else if:

- **You want live monitoring and alerting.** NovaFabric is not an APM and does not
  try to be: it does no live metric monitoring. Langfuse, for one, documents metric alerts [7]; check
  the other tools' docs for what they offer.
- **You want a hosted service with a team UI and zero operations.** There is no
  SaaS, no account system, and no plan to build one.
- **You want a prompt playground or a hosted A/B testing platform.** Not built, not planned. (Local, record-only variant attribution and dataset-experiment comparison exist — `nova capture --experiment/--variant`, `nova experiment run/compare`, `nova diff --group-by variant` — experimental.)
- **You need a battle-tested tool right now.** NovaFabric is pre-1.0. The
  capsule format is not frozen and will change before v1.0.
- **Your workload is a classic ML training sweep and you want metric comparison.**
  That is what experiment trackers such as MLflow and W&B are built for; NovaFabric
  does not compare learning curves.

## Where NovaFabric is genuinely better

- **Showing that a recorded run has not been altered, months later, to someone who does
  not trust you.** A sealed capsule (sealing is opt-in: a `novaseal.yaml` and your own
  key; experimental) is signed, can carry an RFC 3161 timestamp, and verifies with no server and no
  network. A seal proves the record is unchanged since the holder of the key signed it;
  it does not prove the record is complete. If that holder is you, it does not by itself
  prove that you did not change the record and sign it again: give the other party the
  capsule digest or the log head early, or use a timestamp from an authority they trust.
- **Replaying a run against its recorded model responses** — recorded model calls on the
  supported surfaces are served from the capsule, so those calls are never sent live and
  spend no model tokens: OpenAI and Anthropic SDK calls (sync or async, streamed or not; Anthropic: experimental, tested mostly against a stand-in SDK)
  and, experimental, Ollama, AWS Bedrock `Converse` and other model-provider hosts in the
  URL registry ([support matrix](architecture/replay-modes.md#support-matrix)). A strict
  replay refuses, before anything runs, a capsule holding a recorded model call it cannot
  serve; under `--permissive` such a call runs live and is counted in `model_calls_live`
  when it goes through `httpx`, `requests` or `urllib3`. A model request the capture never
  recorded is refused before it is sent when it goes through `httpx`, `aiohttp`, `requests`
  or `urllib3` to a known model-API path, or with a JSON body that names a model and its input,
  on any host (experimental). Others
  (a raw socket, `urllib.request`, a streamed body to another path on a host with no recorded call:
  [what is not detected](architecture/replay-modes.md#the-mocked-replay-contract-adr-0300-adr-0304))
  in the replayed Python process or a Python child are seen only as a network connection: past
  loopback it fails a strict replay (`unserved_network`), to loopback it is only counted. Only IPv4/IPv6
  `connect` calls on Python sockets are seen: a connection native code opens itself
  (`grpcio`; `httpx.AsyncClient` on a `uvloop` event loop) or a Unix socket is not counted: it is named as a gap, and the verdict is then not `faithful` (experimental). On Linux, loading any other compiled library that can open connections also keeps the verdict from `faithful` (experimental); on other systems what a library imports cannot be read, so a compiled module outside the standard library and a short list of known ones does the same, as does a library opened by a path outside the system's directories ([limits](architecture/replay-modes.md#unlisted-compiled-libraries)). A DNS lookup does not change the verdict; a datagram sent with `sendto` is counted. `--hermetic`
  (experimental, Linux) runs the replay without network access. A non-Python child process is not observed: the replay
  reports it in `child_processes_unobserved`, and `--hermetic` contains it. A capsule whose command is not a
  Python interpreter or script (a shell, `uv run`) gets no `faithful` verdict, and neither does one
  whose recorded file effects are not all compared (a served tool's file write is not repeated). MCP tool results, `record.tool` functions and the experimental Google
  ADK, OpenAI Agents SDK and LangChain / LangGraph tool seams are served too; every other
  tool runs live. Replay fidelity has not been independently evaluated; check it for your
  own workload (`nova replay --require-faithful`, experimental).
- **Structural diff between two runs** — not "metric A went up", but *what changed
  in the execution*.
- **Air-gapped and regulated environments.** No telemetry, no update checks, no
  internet requirement for core features.
- **HPC and SLURM workloads.** Capture works on a login node with no daemon and no
  privileged access — a genuinely under-served case.
- **Regulatory evidence.** EU AI Act, ISO/IEC 42001 and CycloneDX AI-BOM exporters
  (experimental) run off the same captured facts. They produce evidence for your
  assessment, never a compliance determination or a certification; see
  [Standards and specifications](standards-conformance.md).

---

## Specific comparisons

### NovaFabric vs Langfuse

**Use Langfuse if** you want LLM observability with a team UI, prompt management and a
playground [8], and metric alerts [7], self-hosted or on Langfuse Cloud [1]. NovaFabric
has no prompt management, no playground and no live metric alerts.

**Use NovaFabric if** you need to replay a run, diff two runs structurally, or hand
an auditor a signed Evidence Bundle that verifies without your infrastructure being up.

**Use both:** NovaFabric emits OpenTelemetry GenAI spans (`nova capture
--emit-otel-genai`) and OpenLineage events, and keeps portable capsules for replay and
audit. Whether your Langfuse deployment ingests those spans is a question for Langfuse's
documentation (not verified here). They are complementary; this is not a migration story.

### NovaFabric vs LangSmith

LangSmith is LangChain's tracing and evaluation service. By default its data lives in
LangSmith's cloud; self-hosting is an add-on to the Enterprise plan [3].

The distinction is ownership: with NovaFabric the artifact is a folder on your
filesystem that you can `tar` and archive for a decade. If your constraint is *"the
data cannot leave our infrastructure"* — regulated industry, national lab,
air-gapped cluster — that constraint alone decides it.

### NovaFabric vs MLflow / Weights & Biases

MLflow is no longer only an experiment tracker. Besides parameters, metrics and model versions it
documents LLM and agent tracing with OpenTelemetry support, human feedback on traces [9], prompt
management [10] and [evaluation](https://mlflow.org/docs/latest/genai/eval-monitor/), all of it
open source and self-hostable. If that is what you need, MLflow is the broader platform.
(The Weights & Biases products are not re-checked here.)

NovaFabric is narrower: it keeps one execution as a portable folder with its environment lock and
secret-scan proof, which you can replay against recorded model replies (tools outside the served
seams still run live) and, when you seal it, later verify without any server. Many teams will
reasonably run both; [what connects them](integrations/mlflow.md) is experimental.

### NovaFabric vs OpenTelemetry alone

OpenTelemetry is a standard, not a product, and NovaFabric emits it rather than
competing with it. Raw OTel gives you spans in a backend; it does not give you a
portable folder, a replay engine, an environment lock, a redaction proof, or a
signature. If a span in Jaeger answers your question, you do not need NovaFabric.

### NovaFabric vs "just save the logs"

The honest baseline, and it works longer than people expect. It stops working when
you need to show the logs were not edited, re-run the workload against the recorded
model replies, know which package versions were installed, or show what a secret scan
checked and redacted. Those are the four things a capsule adds (the first needs a seal or
a signed Evidence Bundle; the scan record is not proof that no secret remains).

---

## Frequently asked

**Is NovaFabric production-ready?** It is **beta**. Local capture, replay, diff,
lineage and signed Evidence Bundles are labelled *works today* in the README. Capsule sealing
(opt-in), server mode, the
cluster-scale collector, and the dashboard are `experimental`. The capsule format
is **not frozen** — expect schema changes before v1.0. Read
[the roadmap](../ROADMAP.md) before betting a production pipeline on it.

**Does it send any data anywhere?** Not unless you configure it to. No telemetry, no
update checks, no analytics, and NovaFabric's local-mode features need no internet (a
workload you run may). Features you set up, such as a timestamp authority or an export
destination, send what they need to send.

**Does it work without a server or database?** Yes — that is the default mode. A
server is optional and exists for teams sharing capsules.

**Does it capture my prompts and responses?** Yes, inside the capsule. When a Python
workload's model calls are captured, the request messages and response text are written
to `model-calls.jsonl` in your capsule, on your machine, after the built-in secret scan
(65 API-key and token rules; PII masking is a separate opt-in). What is opt-in is sending
content anywhere else: `--emit-otel-genai` exports spans without content unless you
also pass `--capture-content`.

**Which frameworks does it support?** Capture is framework-agnostic — it wraps a
command. Twelve experimental adapters add richer detail (smolagents is new in v0.109.0): LangGraph, CrewAI, AutoGen,
DSPy, LlamaIndex, Haystack, Pydantic AI, Hugging Face smolagents, the OpenAI Agents SDK, Google ADK, Bedrock
AgentCore and A2A. MCP tool calls are captured by a hook and by the experimental
`nova mcp-proxy`. See [the architecture map](architecture.md).

**Can I use it with my existing observability stack?** Yes, and that is the
intended shape. Emit OTel GenAI to your backend, keep capsules for replay and
evidence.

---

## See also

- [Benchmarks](benchmarks.md) — reproducible numbers, with the commands
- [Concepts](concepts.md) — the five primitives and the replay modes
- [Architecture](architecture.md) — the subsystem map and design invariants
- [Roadmap](../ROADMAP.md) — what is shipped, experimental, and planned
- [Getting started](getting-started.md)

*Found something unfair or out of date here? That is a bug —
[open an issue](https://github.com/MSKazemi/novafabric/issues/new?template=documentation.yml).
Comparisons rot, and a comparison that flatters us is worse than useless.*
