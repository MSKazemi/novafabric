# NovaFabric examples

Runnable examples, each answering a different "why would I use
NovaFabric?" question. Most are regression tests under
`tests/test_example_*.py`, so the docs cannot drift from working code.

## The examples

| Example | Use it to see... | External deps |
|---|---|---|
| [`minimal-agent-run/`](minimal-agent-run/) | NovaFabric capturing a real Anthropic LLM round-trip into a single capsule | `anthropic`, `ANTHROPIC_API_KEY` |
| [`replay-and-diff/`](replay-and-diff/) | Why replay and diff matter — capture two runs of the same script with a controlled change, then have NovaFabric tell you what differs | none (pure stdlib) |
| [`lineage-chain/`](lineage-chain/) | What the lineage graph answers — "if this dataset changes, which runs depend on it?" | none (pure stdlib) |
| [`spkg-anomaly-scan/`](spkg-anomaly-scan/) | The Security & Provenance KG flagging a suspicious lineage edge with a MITRE ATT&CK label (`nova kg detect`, experimental) | none (pure stdlib) |
| [`eval-and-intervention/`](eval-and-intervention/) | The zero-token eval loop (`nova eval offline`, `nova diff --significance`) and counterfactual intervention replay (`nova replay --mode intervention`, experimental) | none (pure stdlib) |
| [`prompt-and-analytics/`](prompt-and-analytics/) | Why manage prompts as versioned, labeled assets and analyze runs offline — `nova prompt`/`label`, variant-tagged captures, then `nova query`/`view`/`trend`/`session`/`diff --group-by variant` (experimental) | none (pure stdlib) |
| [`skill-check/`](skill-check/) | An agent that checks a skill file (`SKILL.md`) against the registered version before it follows it, and stops when an instruction was hidden in the file or the label moved (experimental; scripted, no model) | none (pure stdlib) |
| [`azure-openai/`](azure-openai/) | NovaFabric working against non-default OpenAI endpoints (Azure, on-prem, gateways) | `openai`, Azure deployment |
| [`langchain-agent/`](langchain-agent/) | Capturing a real LangChain (+ LangGraph) tool-using agent without code changes | `langgraph` + `langchain-anthropic` *or* `langchain-openai` + key |
| [`smolagents-capture/`](smolagents-capture/) | Capturing a Hugging Face **smolagents** agent: one capsule per run, a span per step, a record per tool call; no model or token needed (experimental, since v0.109.0) | `smolagents` (skips cleanly without it) |
| [`blackbox_demo/`](blackbox_demo/) | End-to-end "black box for agents" walkthrough (capture → seal → verify → replay) | none (pure stdlib) |
| [`langfuse-demo/`](langfuse-demo/) | A run that works and one that fails, captured, sealed and exported to a **stand-in** for Langfuse, with an outage, a lost answer, a wrong key and an altered capsule, and a made-up prompt link and score file read back (experimental; the stand-in is not Langfuse) | none (no Langfuse needed) |
| [`langfuse-export/`](langfuse-export/) | Send one capsule's call metadata over OTLP/HTTP, next to Langfuse; uses a local stand-in receiver (experimental) | `openai` |
| [`evidence_lab/`](evidence_lab/) | One deterministic, deliberately unsafe incident captured for real: a strict loopback fixture model, two read-only `record.tool` calls and one genuine OpenAI SDK call under `nova capture`, with a policy oracle; the default walkthrough (EvidenceLab D2) adds a corrected variant, a registered input asset with declared lineage (read back from the registry), `nova diff`, separate task / capture / integrity / replay verdicts and a check that no written file holds a planted, made-up key, with an opt-in signed-offline profile | `openai` (skips with exit 77 if missing) |
| [`ray-serve-capture/`](ray-serve-capture/) | Capturing what a client saw calling a **Ray Serve** endpoint (synthetic, CPU-only; success, error, timeout, stream, cancel; experimental), with per-request receipts, a replica crash and a latency comparison in `demo.py` | `ray[serve]` for the server (skips cleanly without it) |
| [`kuberay-rayjob/`](kuberay-rayjob/) | Run Capsules written by the worker pods of a **KubeRay RayJob**, copied out after the Ray cluster is gone and checked offline (synthetic; experimental; see [the guide](../docs/integrations/kuberay-rayjob.md)) | docker, kind, kubectl, helm |
| [`runai-reference/`](runai-reference/) | A synthetic agent captured locally and bound to synthetic **Run:ai** records with a signed statement (experimental; never run on Run:ai) | `openai` (skips with exit 77 if missing), repository checkout |
| [`openshift-like-demo/`](openshift-like-demo/) | A **simulated** read-only cluster investigation over MCP, with a genuine and two altered Evidence Bundles verified offline (experimental; no cluster; not a Red Hat integration) | none (pure stdlib) |
| [`k8s-two-tenant-binding/`](k8s-two-tenant-binding/) | MCP tool calls of **two tenants** bound to a real Kubernetes API server's audit log on a throwaway kind cluster, with evidence swapped between the tenants (experimental; a scripted agent and an example MCP server) | Docker, kind, `kubectl` |
| [`k8s-in-pod-capture/`](k8s-in-pod-capture/) | **`nova capture` inside a Kubernetes Job**: a non-root pod without API access or a writable root file system records one model call and one MCP tool call, and a workload that is not Python says that its calls were not captured (experimental, run once on a one-node kind cluster; stand-ins for the model and the tool) | Docker, kind, `kubectl` |
| [`evidence-handover/`](evidence-handover/) | Three **synthetic** runs, two handed to a reviewer who verifies them offline with a pinned key and learns which run was left out (experimental) | none (pure stdlib) |
| [`mlflow-demo/`](mlflow-demo/) | Two synthetic runs, captured, sealed and diffed, then linked and published to a **simulated** MLflow, with tamper and outage cases and an imported OTLP trace beside a native capture (experimental; never run against an MLflow server) | none (no MLflow needed) |
| [`mlflow-trace-to-fix/`](mlflow-trace-to-fix/) | A run that a reviewer marked wrong in a **simulated** MLflow, traced to its capsule, replayed with the old and the fixed code, and checked offline (experimental; never run against an MLflow server; a passing replay does not show that production is fixed) | none (no MLflow needed) |
| [`hpc-slurm-job/`](hpc-slurm-job/) | The intended way to capture a **Slurm batch job** — and what the capsule records about it (job id, partition, cluster, a hashed node list; experimental). `submit.sh` skips with no `sbatch` | Slurm to submit; none to run locally |
| [`docker-run/`](docker-run/) | What a capsule of a **containerized** run actually contains — and what it does not (the env lock describes the host; the runner and the resolved image digest are recorded, experimental; a stock image cannot run the LLM-call hooks). `run.sh` skips with no daemon | Docker daemon |
| [`airflow-dag/`](airflow-dag/) | An **Airflow 3** DAG that captures a synthetic agent on success and failure, then gates a downstream task on `nova validate` (experimental; run on Airflow 3.4.1, one machine) | Airflow 3.4 for the DAG; none for the helper |
| [`notebook-capture/`](notebook-capture/) | The two working ways to capture **Jupyter notebook** work — and the four things a notebook capsule does not contain (cell output among them) | `nbconvert` + `ipykernel` in the same env as NovaFabric; none for the `run_cells.py` path |
| [`hf-static-space/`](hf-static-space/) | A static, offline, synthetic page for looking inside two recorded runs: timelines, a structural diff, a checksum lab and real `nova verify` / `nova diff` transcripts (experimental; not a signature verifier; not published anywhere) | none (stdlib; rebuilding needs `nova` installed) |
| [`typescript-ai-sdk/`](typescript-ai-sdk/) | A **TypeScript** agent (Vercel AI SDK) whose OpenTelemetry spans become sealed capsules, checked offline with an altered copy; scripted model, no key (experimental; an import, not native capture) | Node 22.6+ and npm (skips with exit 77 if missing), `novafabric[serve]` |
| [`plugin-hook-reference/`](plugin-hook-reference/) | The wire-level hook plugin contract — a minimal third-party capture plugin | none (pure stdlib) |

Support directories (not runnable examples): `assets/` (sample asset
specs), `capsules/` (sample captured capsules), `reports/` (sample
report output), `catalogs/` (bring-your-own control catalogs holding IDs
only, such as [`aiuc-1-ids-only.yaml`](catalogs/aiuc-1-ids-only.yaml), and
[`aiuc-1-id-sources.yaml`](catalogs/aiuc-1-id-sources.yaml), which records where each tier was
read).

The stdlib-only examples run in any clean checkout. The provider-backed
ones need keys and SDKs but **all indexed examples exit cleanly with a
skip message** when prerequisites are missing — safe in CI and on
first-time clones.

## Quick sanity sweep (no keys needed)

```bash
# replay-and-diff
AGENT_MODE=baseline uv run nova capture --output-dir examples/replay-and-diff/runs python examples/replay-and-diff/agent.py
AGENT_MODE=regressed uv run nova capture --output-dir examples/replay-and-diff/runs python examples/replay-and-diff/agent.py
ls examples/replay-and-diff/runs/

# lineage-chain
for s in train-v1 eval-v1 promote-v1; do
  uv run nova capture --output-dir examples/lineage-chain/runs python examples/lineage-chain/step.py $s
done
uv run nova lineage blast-radius local:datasets/training-set@1.0.0

# hpc-slurm-job and notebook-capture, without a scheduler or Jupyter
NOVAFABRIC_EXAMPLE_OUT=/tmp/metrics.json \
  uv run nova capture --output-dir /tmp/nova-hpc -- python3 examples/hpc-slurm-job/payload.py
NOTEBOOK_OUTPUT_DIR=/tmp/nova-nb uv run nova capture --output-dir /tmp/nova-nb -- \
  python3 examples/notebook-capture/run_cells.py examples/notebook-capture/analysis.ipynb
```

## Why aren't there separate LangGraph / deepagents examples?

Because **`langchain-agent/` covers them transitively**. LangChain, LangGraph,
and deepagents all bottom out at the same provider SDKs
(`langchain-openai`, `langchain-anthropic`) and HTTP transports
(`httpx`, `requests`) that NovaFabric already hooks. One LangChain
example therefore covers the same capture path for the family, with the
same limits (see its README, including what is not recorded with
`langchain-openai`).

If you find a real capture *gap* specific to LangGraph or deepagents
(some path that doesn't go through the shared transports), open an
issue — that's a fix-first item in core, not a new example to bandage
around.

## Why aren't there OpenAI Agents SDK / litellm / Vercel AI SDK examples?

For the same reason: they all wire-level capture identically because
they use the same HTTP transports. The
multi-vendor strategy RFC
made wire-level the primary growth axis for exactly this reason —
one hook covers many frameworks.

## Adding new examples

Examples are deliberately bounded. Before adding one, check:

1. **Does it answer a *new* "why" question** — or is it a feature demo
   of an existing one? Feature demos rot.
2. **Is the framework you want to demo not already covered transitively**
   by an existing example via shared transports?

If yes to (1) and (2), add it with:

- A `README.md` opening with **"Use this when you want to..."**.
- A regression test at `tests/test_example_<name>.py` that runs the
  example end-to-end and asserts user-visible behavior.
- **Clean skip behavior** when external resources (keys, network, heavy
  optional deps) are unavailable.

See the [contributing guide](../CONTRIBUTING.md) and the
[tutorials](../docs/tutorials/README.md) for
context.
