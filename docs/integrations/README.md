# Integrations

How to run NovaFabric alongside something else. Each guide is written against the
integration's own source of truth and says plainly what it does **not** cover.

| Guide | Status | What it is for |
|---|---|---|
| [GitHub Actions](github-actions.md) | **works today** | Capture a CI step as a capsule and upload it as a build artifact. |
| [Hugging Face](huggingface.md) | **experimental** (new in v0.109.0) | Capture `smolagents` agent runs and Inference Providers calls; opt-in Hub revision receipts and evaluation receipts. Mocked replay serves recorded Inference Providers calls from their recorded bytes; `smolagents` tools always run live. |
| [promptfoo and garak test runs](test-run-reports.md) | **experimental** | Turn a result file those tools already wrote into a run capsule with per-case verdicts. Python API; does not run the tools. |
| [TypeScript agents: Vercel AI SDK](typescript-ai-sdk.md) | **experimental** | Import the OpenTelemetry spans of an AI SDK 7.1.18 agent into a capsule through `nova serve`, and what that import leaves out. Not native capture, no replay. |
| [MLflow](mlflow.md) | **experimental** | Support matrix: link a run to a capsule, publish offline runs later, look a run ID up, import human feedback, record score provenance, and send or import traces over OTLP. Python API only, except comparing a run with a capsule; checked once against an MLflow 3.19.0 server. |
| [MLflow registered models](mlflow-registry.md) | **experimental** | State which registry model version a run used: recorded in the capsule, or signed beside it. Python API only; checked against one MLflow 3.19.0 server. |
| [Offline evidence proof card](proof-card.md) | **experimental** | Summarise one offline verification of a capsule as Markdown, with what stayed unverified and the verify command. Python API only. |
| [Langfuse export (OTLP/HTTP)](langfuse.md) | **experimental** | Send one capsule's call metadata, never its content, to Langfuse or another OTLP/HTTP JSON receiver. Optional bounded queue, retry and delivery receipt. Python API only; tested against a self-hosted Langfuse 4.104.0 ([what was tested](langfuse-test-matrix.md)). |
| [Langfuse import (observations API)](langfuse-import.md) | **experimental** | Read one Langfuse trace's call metadata, never its content, into a run capsule. Read-only, bounded, Python API only; tested against a self-hosted Langfuse 4.104.0. |
| [Failing runs to regression datasets](regression-datasets.md) | **experimental** | Promote a reviewed failing run into a local, versioned experiment dataset. Python API only. |
| [NVIDIA Run:ai](runai.md) | **experimental** (offline only, synthetic data) | Sign a statement about one exported Run:ai workload, bind it to a capsule, and try it with a local reference agent. No connector; never run on Run:ai. |
| [Ray Core](ray-core.md) | **experimental** | Opt-in decorator that writes one capsule per observed execution of a Ray task or actor method. |
| [Ray Core on KubeRay (RayJob)](kuberay-rayjob.md) | **experimental** | One RayJob on a throwaway kind cluster whose worker pods write capsules to a volume, copied out and checked offline. A test setup, not a production one; it lists what it does not cover. |
| [Ray Serve requests](ray-serve.md) | **experimental** | Opt-in decorator that writes at most one metadata-only capsule per request handled by a deployment method, with the outcome of a streamed answer. Not a complete request log: receipts are dropped under load, and later receipts say how many. Tested with fakes and run against Ray Serve 2.61.0 on one machine. |
| [What Ray evidence shows, by source](ray-qa-matrix.md) | **experimental** | For Ray Core, Train, Serve and the offline reader: what a missing, partial, altered or forged record looks like, the test that shows it, and which claims the evidence supports. |
| [Ray Train workers](ray-train.md) | **experimental** | Opt-in decorator that writes one capsule per training-worker execution, with rank, world size and checkpoint digests marked verified or self-reported. Mostly tested with a stand-in; run with two workers on a real Ray 2.61.0 on one machine, not on a multi-node cluster. |
| [Writing a hook plugin](writing-a-hook-plugin.md) | **experimental** | The wire-level capture plugin contract, for instrumenting an SDK NovaFabric does not know about. |
| [MCP evidence server (stdio)](mcp-evidence-server.md) | **experimental** (new in v0.110.0) | Let an MCP client list, summarize and verify local capsules offline, read-only, within directories you name. No prompt or response content is returned. |
| [MCP client setup](mcp-client-setup.md) | **experimental** (new in v0.110.0) | Configure Claude Code (connection verified), Claude Desktop, Cursor, VS Code (not verified) or any stdio client for the evidence server; what it exposes; an offline sealed-versus-tampered check; troubleshooting. |
| [MCP Registry submission checklist](mcp-registry-checklist.md) | **planned** (not submitted) | What must be true before the evidence server is listed in an MCP registry, and which items are not met today. |
| [Claude Code plugin](https://github.com/MSKazemi/novafabric/tree/main/integrations/claude-plugin) | **experimental** | Four Claude Code skills, installed with `/plugin marketplace add MSKazemi/novafabric` and `/plugin install novafabric@novafabric`. One captures a Python agent's runs; one deploys the REST API server or the dashboard; two (`novafabric-audit`, `novafabric-debug`, experimental) answer questions about recorded runs read-only, through the evidence server's list, summary and verify tools. Skills only: no hooks, MCP server or executables. |

## Not here yet

These are honest gaps rather than an oversight — nothing packaged ships for them:

- **GitLab CI, Jenkins, CircleCI, Buildkite.** The pattern generalises (wrap the
  command in `nova capture`, archive the output directory), but there is no
  packaged integration to point you at.
- **Airflow.** Nothing on PyPI. The repository has an
  [experimental operator package](https://github.com/MSKazemi/novafabric/tree/main/integrations/airflow)
  to install from a checkout. Supports Airflow 3.4, run on 3.4.1 on one machine. There is also a
  [synthetic DAG example](https://github.com/MSKazemi/novafabric/tree/main/examples/airflow-dag).
- **Prefect, Dagster.** Same shape, same absence.
- **Slurm and Kubernetes** are *runners*, not integrations — see
  [`examples/hpc-slurm-job/`](https://github.com/MSKazemi/novafabric/tree/main/examples/hpc-slurm-job)
  and [`examples/docker-run/`](https://github.com/MSKazemi/novafabric/tree/main/examples/docker-run).

If you build one, a PR adding a guide here is welcome — see
[CONTRIBUTING.md](https://github.com/MSKazemi/novafabric/blob/main/CONTRIBUTING.md).
