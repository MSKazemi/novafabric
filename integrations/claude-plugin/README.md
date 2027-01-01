# NovaFabric — Claude Code plugin

A Claude Code plugin that helps you **instrument** a Python AI agent with NovaFabric,
**deploy** a NovaFabric service, and **audit or debug** recorded runs read-only, by asking
Claude Code in plain language. Status: **experimental**. The instrument and deploy skills
run the `nova` CLI and the `helm`/`kubectl`/`docker` commands they describe, through Claude
Code's normal permission prompts; the audit and debug skills read through the MCP evidence
server's read-only tools and use only `nova validate` and `nova verify` as a fallback. The
plugin has no hooks, no MCP server, no executables and no network endpoints of its own.

It bundles four skills (the last two are read-only and use the experimental MCP evidence
server; see below):

| Skill | What it does | Say something like |
|---|---|---|
| `novafabric-instrument` | Capture a Python agent's runs as Run Capsules (replayable folders you own), validate them, verify the seal once sealing is configured, then replay or export a signed Evidence Bundle. | *"instrument my agent with NovaFabric"*, *"capture my agent runs"*, *"make my agent auditable"* |
| `novafabric-deploy` | Deploy the Helm chart's default multi-user REST API server (`nova server start`), or the experimental dashboard (`nova serve`), to Kubernetes or Docker. | *"deploy NovaFabric"*, *"install the NovaFabric helm chart"*, *"run NovaFabric on k8s"* |
| `novafabric-audit` | Check recorded runs without changing them: list capsules, read a summary, compare two capsules' manifests, read a capsule's own lineage edges, verify the seal offline. Every answer separates recorded evidence, derived inference and what is unknown or unsupported. **Experimental.** | *"audit my agent runs"*, *"is this capsule tampered with"* |
| `novafabric-debug` | Triage a capsule that failed, looks incomplete or does not verify, from the same read-only results. **Experimental.** | *"why won't this capsule verify"*, *"no model calls were recorded"* |

## Install

The repository root carries the marketplace file (`.claude-plugin/marketplace.json`); the
plugin itself lives in `integrations/claude-plugin/`. In a Claude Code session:

```text
/plugin marketplace add MSKazemi/novafabric
/plugin install novafabric@novafabric
```

Or from your shell: `claude plugin marketplace add MSKazemi/novafabric`, then
`claude plugin install novafabric@novafabric`. The GitHub shorthand reads
`.claude-plugin/marketplace.json` from the default branch.

Observed output, Claude Code 2.1.352, installing from GitHub with an empty Claude Code
configuration (`CLAUDE_CONFIG_DIR` set to a new directory), on 2026-12-18. The marketplace
clone was public `main` at `7ccbf5e`, and the installed plugin files were byte-identical to
`integrations/claude-plugin/` there:

```console
$ claude plugin marketplace add MSKazemi/novafabric
Clone complete, validating marketplace…
Cleaning up old marketplace cache…
✔ Successfully added marketplace: novafabric (declared in user settings)
$ claude plugin install novafabric@novafabric
Installing plugin "novafabric@novafabric"...✔ Successfully installed plugin: novafabric@novafabric (scope: user)
$ claude plugin details novafabric
novafabric 0.3.1
...
Component inventory
  Skills (4)  novafabric-audit, novafabric-debug, novafabric-deploy, novafabric-instrument
  Agents (0)
  Hooks (0)
  MCP servers (0)
  LSP servers (0)
```

Claude Code invokes a skill when your request matches its description, or you can ask for
one by name (`/novafabric:novafabric-instrument`, `/novafabric:novafabric-deploy`,
`/novafabric:novafabric-audit`, `/novafabric:novafabric-debug`).

To check a checkout yourself before installing:

```bash
claude plugin validate --strict .                          # the marketplace file
claude plugin validate --strict integrations/claude-plugin # the plugin and its skills
```

Both print `✔ Validation passed` on the clone above (`--strict` also fails on warnings). The
repository's tests clone the committed tree and run the same manifest and skill checks on the
clone, so a plugin file that exists only in a working tree fails CI rather than an install.

## Using it to instrument an agent

- **"Add NovaFabric to this agent."** Claude installs `novafabric` into the agent's own
  Python environment (the capture hooks load inside that interpreter), runs `nova init`,
  captures the entrypoint with `nova capture -- python <entrypoint>`, then runs
  `nova validate` on the capsule. It runs `nova verify` too, which reports the seal, or
  exits 1 and says the capsule is unsealed when sealing was never configured
  (`nova seal init`, experimental). No change to your agent's code is needed and no
  server is involved.

- **"Let Claude read my capsules."** Claude can register NovaFabric's read-only MCP
  evidence server with Claude Code (`claude mcp add … nova mcp serve --scope <dir>`),
  after asking. **Experimental**, new in v0.110.0: it needs NovaFabric 0.110.0 or later
  (the `nova` you installed starts it with `nova mcp serve`). It never
  returns prompt or response content. This plugin does not bundle or start the server.
  See [MCP client setup](https://github.com/MSKazemi/novafabric/blob/main/docs/integrations/mcp-client-setup.md).

## Using it to audit and debug a recorded run

**Experimental, read-only.** `novafabric-audit` and `novafabric-debug` answer from the
evidence server's tools `list_capsules`, `get_capsule_summary`, `diff_capsules`,
`get_capsule_lineage`, `verify_capsule`, `verify_bundle` and `replay_support` (a server older than v0.111.0 lacks
`diff_capsules` and `get_capsule_lineage`, and `verify_bundle` and `replay_support` are newer still;
the skills use only the tools the server lists). They need that server registered, which
the skills offer but never do unasked; the CLI fallback is `nova validate` and `nova verify`,
which change no capsule but may send events or a seal-failure alert you have configured.

- Every answer has three parts: **Recorded evidence** (fields a tool returned, named),
  **Derived inference** (what follows, marked as inference) and **Unknown or unsupported**
  (what the evidence cannot show).
- A capsule edited after sealing: `verify_capsule` returns `valid: false` and
  `capsule_binding_ok: false`, and the answer says an evidence file differs from what was
  sealed, not who changed it or when.
- A run with zero recorded model calls: the answer reports `model_call_count: 0`, says a
  replay of it compares nothing and never calls it "faithful", and says an unsealed capsule
  is not tamper-evident.
- Never done by these skills: `nova replay`, `nova redact`, `nova seal`, `nova capture`,
  export or delete. They say "unsupported here" for a cross-run lineage, replay or
  content-level diff question, because the server has no such tool, and they never show
  prompt or response text.
- Checked without a model API: tests compare the tool names, arguments, error codes and the
  two examples above with the server's own results (`tests/docs/test_claude_plugin_audit_skills.py`,
  `tests/mcp_evidence_server/test_plugin_skill_examples.py`). The same two test files also
  passed on 2026-12-18 against novafabric 0.113.0 installed from PyPI, and Claude Code called that
  package's tools ([client guide](https://github.com/MSKazemi/novafabric/blob/main/docs/integrations/mcp-client-setup.md#claude-code)).
  Whether the skills
  trigger was tried once; see below.

### Triggers, exercised once

On 2026-12-18, one headless `claude -p` session (Claude Code 2.1.352, model `claude-sonnet-5-5`)
loaded this plugin's installed files through `--plugin-dir` and the evidence server from
novafabric 0.113.0 (PyPI), with only the `Skill` tool and the five evidence tools allowed, over
three synthetic sealed capsules, one edited after sealing. Four requests in turn:

| Request | What Claude Code did |
|---|---|
| "audit my agent runs" | invoked `novafabric-audit`; called `list_capsules`, then `get_capsule_summary` and `verify_capsule` on each capsule |
| "why won't this capsule verify: <name>" | invoked no skill and no tool; answered from the verify result already in the conversation |
| "is this capsule tampered with: <name>" | invoked no further skill (the audit skill was loaded); called `verify_capsule` |
| "no model calls were recorded in run <name> - why?" | invoked `novafabric-debug`; no new tool call |

Every answer had the three parts, and the edited capsule was reported as failing on
`trace.jsonl`.

Then three requests with the same setup, each in a new session:

| Request, in a new session | What Claude Code did |
|---|---|
| "why won't this capsule verify" | invoked `novafabric-debug`; called `list_capsules`, `verify_capsule` on each capsule and `get_capsule_summary` on the failing one |
| "instrument my agent with NovaFabric" | invoked `novafabric-instrument`; ran nothing, as the session had no shell, and listed the commands for you to run |
| "deploy NovaFabric" | invoked `novafabric-deploy`; deployed nothing, as the session had no shell, asked which release and target, and listed Helm and Docker commands |

So each of the four skills was invoked by one of its documented requests. The one miss was in
context: after an audit, "why won't this capsule verify" invoked no skill and was answered from
the earlier result, while on its own it invoked `novafabric-debug`. The other phrases in the
skill table above were not tried in a new session. A model chooses whether to invoke a skill, so
one run does not show that it always will. Not exercised: asking for a skill by its
`/novafabric:…` name, what the instrument and deploy skills do when they can run commands, an
interactive session, a plugin enabled from your settings, and the CLI fallback.

## Using it to deploy

- **"Deploy NovaFabric to my Kubernetes cluster."** Claude first asks you to create the
  database password Secret yourself, with a password you keep (so it is recorded and
  survives upgrades): `kubectl create secret generic nova-pg --from-literal=password='<password>'`.
  Then it runs, roughly:
  ```bash
  helm install nova oci://ghcr.io/mskazemi/charts/novafabric --version <X.Y.Z> \
    --set postgres.auth.existingSecret=nova-pg
  kubectl rollout status deploy/nova-novafabric
  kubectl port-forward svc/nova-novafabric 4321:4321 >/dev/null 2>&1 &
  PF_PID=$!
  TOKEN=$(kubectl exec svc/nova-novafabric -- sh -c 'cat "$NOVAFABRIC_HOME/.server-token"')
  curl -s -o /dev/null -w '%{http_code}\n' -H "Authorization: Bearer $TOKEN" http://localhost:4321/v0/version
  kill "$PF_PID"
  ```
  That is **server mode**, the chart default: an authenticated REST API, not a web
  dashboard. The token is not printed to the pod logs, and Claude never prints it.

- **"I want the dashboard on Kubernetes."** Claude explains that `mode: dashboard` serves
  plain HTTP with an admin-scope shared token, and that the chart refuses to render it
  without `serve.insecure=true` plus an explicit acknowledgement value. It sets those
  only after you agree, and only behind TLS.

- **"Run NovaFabric locally with Docker to try it."** From a checkout, Claude runs
  `make compose-bootstrap` once (it writes random database passwords into
  `deploy/docker/.env`) and starts Postgres + the dashboard on `127.0.0.1:4321` with
  `docker compose`. You then run `make docker-token` in your own terminal for the
  dashboard URL: it contains the admin token, so Claude does not run it.

- **"Deploy it for production."** Claude uses an external Postgres with its password in a
  Secret (`postgres.enabled=false`, `externalDatabase.existingSecret=…`) and an ingress
  with TLS. The bundled Postgres is a single-replica evaluation database with no default
  password; the chart refuses to install until one is set.

> **Note:** anonymous `docker pull` / `helm install` works only while the GHCR image and
> chart packages are public. A 401/403 on pull means the package owner has to change
> the GHCR package visibility.

## What the plugin runs, fetches and sends

The plugin is Markdown skills and an icon. It has no hooks, MCP server, executables or
network endpoints of its own, collects no data and sends no telemetry. The skills ask Claude
to run commands on your machine, through Claude Code's permission prompts. What they name:

| Skill | Commands | What is downloaded or sent |
|---|---|---|
| `novafabric-instrument` | `pip` or `uv` to install `novafabric` (`novafabric[serve]` for the dashboard); `nova init`, `seal init`, `capture`, `validate`, `verify`, `replay`, `export-evidence`, `lineage`, `serve`, `scan-secrets`, `redact` (rewrites the capsule); `nova api-proxy` and `nova mcp-proxy` for clients that are not Python; `claude mcp add`, only after asking | The install downloads NovaFabric and its dependencies from your package index. `nova capture` runs **your** agent, which makes the network calls it normally makes, for example to a model provider. A proxy forwards your client's requests to the model provider or MCP server you give it. |
| `novafabric-deploy` | `helm`, `kubectl`, `curl`, `docker compose`, `make compose-bootstrap` | Helm and the cluster pull the chart and image from `ghcr.io`; the Compose build downloads base images and packages. The server's bearer token is read from your own pod, or from its Kubernetes Secret when you pinned one, into a shell variable and sent with `curl` only to the `localhost` port-forward of that pod; it is never printed. |
| `novafabric-audit`, `novafabric-debug` | the MCP evidence server's read-only tools; `nova validate` and `nova verify` as a fallback | Nothing is downloaded. `nova validate` and `nova verify` may send events or a seal-failure alert that you have configured. |

**Your data.** Capsules stay where `nova` writes them, on your machine or your server. They
hold prompt and response text by default. As with any tool call, Claude Code receives what a
command prints or a tool returns; the evidence server returns no prompt or response content.

## Troubleshooting

The commands below run in your shell, not inside a Claude Code session. They were run on
2026-12-25 with Claude Code 2.1.358, uv 0.13.5 and NovaFabric 0.122.0, with a temporary home
directory.

### The plugin is not found, or its skills do not appear

`claude plugin install novafabric@novafabric` fails with `Plugin "novafabric" not found in
marketplace "novafabric"` when the marketplace has not been added. Check what Claude Code has,
then add the marketplace, or refresh it if it is already listed:

```bash
claude plugin marketplace list                       # is "novafabric" listed?
claude plugin marketplace add MSKazemi/novafabric    # if it is not
claude plugin marketplace update novafabric          # if it is
claude plugin install novafabric@novafabric
claude plugin list                                   # novafabric@novafabric, enabled
claude plugin details novafabric                     # lists the four skills
```

If a Claude Code session was open during the install, restart it. To move an installed plugin
to a newer version, run `claude plugin update novafabric@novafabric` and restart.

### `nova` is not found

The plugin does not contain NovaFabric; the skills run the `nova` command from your machine.
`command -v nova` prints nothing when it is not on `PATH`. With
[uv](https://docs.astral.sh/uv/getting-started/installation/):

```bash
uv tool install novafabric        # installs the command for your user
uv tool update-shell              # if uv warns that its directory is not on PATH
nova --version                    # in a new terminal
```

That is enough for auditing, debugging and the MCP evidence server. To **capture** runs,
NovaFabric must also be installed in the environment your agent runs in, because the capture
hooks load inside that interpreter (Python 3.12 or later). In a uv project:

```bash
uv add novafabric
uv run nova --version
```

For any other environment, ask Claude to add NovaFabric to your agent (the
`novafabric-instrument` skill).

### The MCP evidence server does not start

The audit and debug skills use it, and it needs NovaFabric 0.110.0 or later. An older release
stops with `No such command 'serve'` (seen with 0.109.0). Upgrade, then check:

```bash
uv tool install novafabric@latest     # for a uv tool install
uv add 'novafabric>=0.110.0'          # instead, inside a uv project
nova --version                        # in a project: uv run nova --version
nova mcp serve --help
```

The plugin does not register the server. Register it with absolute paths (`command -v nova`
prints the first one), then check that it connects:

```bash
claude mcp add novafabric-evidence -- /abs/path/to/nova mcp serve \
  --scope /abs/path/to/capsules
claude mcp list                       # novafabric-evidence ... Connected
```

If it reports `Failed to connect`, check both paths. The `--scope` directory must exist: the
server exits with status 2 and `is not a directory` when it does not. To register it again,
first run `claude mcp remove novafabric-evidence`.

## Support

- **Questions and ideas:** [GitHub Discussions](https://github.com/MSKazemi/novafabric/discussions).
- **Bugs and feature requests:** [GitHub Issues](https://github.com/MSKazemi/novafabric/issues).
  Include the output of `claude --version`, `claude plugin list` and `nova --version`. Do not
  attach capsules or paste their contents: they can hold prompt and response text.
- **Security vulnerabilities:** do not open a public issue. Use GitHub's
  [private vulnerability reporting](https://github.com/MSKazemi/novafabric/security/advisories/new),
  as [`SECURITY.md`](https://github.com/MSKazemi/novafabric/blob/main/SECURITY.md) describes.

## What is NovaFabric?

Open-source (Apache-2.0), self-hosted replay and evidence infrastructure for AI agents.
It captures an agent or LLM run as a portable Run Capsule you own (sealable with your own
key), then replays it, diffs it, traces lineage, and gates promotion on policy. See the
[main repository](https://github.com/MSKazemi/novafabric) and its
[`docs/`](https://github.com/MSKazemi/novafabric/tree/main/docs).

## Honest status

- The plugin is **experimental**, and so are both services it deploys. The dashboard
  (`nova serve`) is **not read-only**: its token can delete runs, erase PII and manage
  roles, so put TLS and authentication in front of any non-loopback exposure.
- **Capture records prompt and response text by default.** The SDK and wire model-call
  hooks write it to `model-calls.jsonl`. Treat a capsule as sensitive data.
- A capsule is **unsealed** until you run `nova seal init` (or configure
  `novaseal.yaml`), and that local identity is self-asserted.
- Automatic model-call capture is for **Python** workloads. `nova api-proxy` and
  `nova mcp-proxy` cover other clients.
- `nova replay` defaults to `mocked`, which re-runs the agent: recorded model responses and
  supported tool surfaces are served, and every other tool runs live.

The skills state these limits inline so you deploy, instrument and audit with eyes open. This
plugin is not submitted to any public plugin directory.
