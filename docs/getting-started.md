# Getting Started with NovaFabric

NovaFabric turns any command — a training script, an AI agent, a notebook cell
runner — into a **Run Capsule**: a structured, secret-scanned, self-contained
directory containing the execution evidence capture observes. Capsules can be
validated, replayed, diffed against each other, exported as signed **Evidence
Bundles**, and fed into a queryable lineage graph — all without modifying the
code you are running.

NovaFabric is **self-hosted**: everything in this guide runs entirely on your own
machine. No accounts, no hosted backend, no telemetry.
NovaFabric itself needs no network: validation, the capsule
checks, diff and lineage work offline. `capture` and `mocked` replay run your workload, which
may need the network. What you produce
is not a trace row in someone else's database — it is a portable, replayable
capsule you own.

## What you will learn

By the end of this guide you will have, on your own machine:

1. Installed NovaFabric and confirmed the `nova` CLI works.
2. Captured a command into a Run Capsule with **zero code changes**.
3. Validated the capsule against its JSON schemas.
4. Captured a real LLM call recorded in OpenTelemetry GenAI semantic conventions.
5. Inspected the secret-scan redaction proof.
6. Replayed a capsule in read-only **forensic** mode.
7. Detected a regression between two runs with structural **diff** — the same
   check you can wire into CI.
8. Queried the **lineage** graph for blast radius and provenance.
9. Exported a signed **Evidence Bundle** an auditor can verify offline.

Allow about 10–15 minutes.

```mermaid
flowchart TB
    subgraph A["Capture"]
        direction LR
        S1["1 · Install"] --> S2["2 · Capture a run"] --> S3["3 · Validate it"]
    end
    subgraph B["Look inside"]
        direction LR
        S4["4 · Capture an LLM call"] --> S5["5 · Inspect the secret scan"] --> S6["6 · Replay, read-only"]
    end
    subgraph C["Compare and prove"]
        direction LR
        S7["7 · Diff two runs"] --> S8["8 · Query lineage"] --> S9["9 · Export signed evidence"]
    end
    A --> B --> C
```

These nine steps exercise all five NovaFabric primitives — **Asset Registry, Run
Capsule, Replay, Lineage, and Evidence Bundle** — end to end. For the concepts
behind each, see [docs/concepts.md](concepts.md); for any single term, see the [Glossary](glossary.md).

---

## What you need

- **Python 3.12 or later**
- `pip` or `uv` (either works; examples show both)
- Any command you want to capture (a script, a one-liner, an agent — anything)

No API keys are required for Steps 1–3 and 6–9. Step 4 (a real LLM call) needs an
Anthropic API key, but you can skip it and the rest of the guide still works.

---

## Step 1: Install

```bash
pip install novafabric
```

Or, if you prefer `uv`:

```bash
uv add novafabric
```

Or as an isolated CLI tool — the right shape when you use `nova` as a command rather
than as a library, because nothing leaks into (or breaks from) any project venv:

```bash
uv tool install novafabric   # same via: pipx install novafabric
```

On Debian, Ubuntu and other distributions that manage their system Python, `pip install`
outside a virtual environment stops with `externally-managed-environment`. Use a virtual
environment, `uv tool install` or pipx there.

#### Adding an extra later

A `uv tool` or pipx install has its own environment, which `pip install` does not reach.
Where `nova` asks for an extra (`nova serve`, `nova doctor --check-extras`,
`nova doctor --check-server`), it prints the command for the way it was installed, for
example:

```bash
uv tool install 'novafabric[serve]'          # installed with uv tool
pipx inject novafabric 'novafabric[serve]'   # installed with pipx
pip install 'novafabric[serve]'              # anything else: in nova's environment
```

The `uv tool` and pipx commands also carry over the extras already recorded for the
install. Run them one at a time and take the next one from a new `nova doctor` run, so
that the second does not undo the first. If `nova` was installed from a path or a URL,
or with index settings, the command adds the extra to the existing environment instead;
a later upgrade or reinstall by the tool may then remove it. Messages from other commands
may still show the `pip` form.

Confirm the install:

```bash
nova --version
# novafabric 0.129.0 (build <commit>)
```

Both `nova` and `novafabric` are the same binary. The examples throughout this
guide use `nova`.

> **Choose a deployment profile?** The [Installation options and software stack](installation.md)
> guide compares Light CLI, Desktop dashboard, Team server, Enterprise controls and
> experimental Factory collection, with required databases and optional services.
>
> **Optional extras.** The base install covers everything in this guide.
> Narrow extras exist for optional integrations (e.g. `pip install
> "novafabric[serve]"` for the experimental dashboard, or `"novafabric[all]"`
> for everything) — see [docs/operator-guide.md](operator-guide.md#package-installation).
>
> Not sure which you have or need? **`nova doctor --check-extras`** lists every extra as
> complete or incomplete and prints the exact install command for the ones you are missing.
> Commands that need an extra also name it when it is absent.

> **To uninstall:** `pip uninstall novafabric` (or `uv tool uninstall`, `pipx uninstall`). Your
> capsules and keys stay in `~/.novafabric`; delete that directory only if you no longer need them.

> **Optional one-time setup.** `nova init` pre-creates the data directories
> (`capsules/`, `keys/`, `replays/`) under `~/.novafabric` and generates a local
> Ed25519 keypair for signing Evidence Bundles (Step 9). It is optional —
> `nova capture` creates what it needs on first use — but handy if you want the
> directory tree in place up front. Re-running it is safe; `nova init --force`
> regenerates the keypair and archives the old one under `keys/archive/`.
>
> `nova init` does **not** seal your captures. Sealing is opt-in: `nova init` prints
> `nova seal init` as an optional next step (see
> [Seal your captures](#optional-seal-your-captures-with-a-local-identity) below).

> **Maturity.** NovaFabric is in beta (v0.129.0 at the time of writing). Most surfaces work today but
> carry `experimental` maturity: interfaces may change before the v1.0 schema
> freeze. On-disk formats are **not** frozen until v1.0. See
> [ROADMAP.md](../ROADMAP.md) for the sequencing.

---

## Step 2: Capture your first run

Wrap any command with `nova capture`. The simplest possible example:

```bash
nova capture python -c "print('hello from nova')"
```

You should see:

```
✓ Capsule written: ~/.novafabric/capsules/01HXAY7M5JZ8R7K4P9DPBYK2WX  (run_id=01HXAY7M5JZ8R7K4P9DPBYK2WX)
✓ replay: nothing was recorded (0 model, 0 tool), so a strict mocked replay has no recorded call to serve and does not check that the workload made none (see nova replay --dry-run)
```

`hello from nova` itself is not shown: capture writes what the command prints to
`outputs/stdout.txt` and `outputs/stderr.txt` in the capsule instead of your terminal.
The path is printed in full (your home directory, not `~`). The second line says what a
strict mocked replay of this capsule would do. This one made no model or tool call, so it says
nothing was recorded; for a run with recorded calls it reads `would serve every recorded call
(2 model, 1 tool)`, with your counts. You may also see a dimmed
`Unregistered assets detected: …` hint pointing at `nova suggest-register`; it is
optional (silence it with `NOVAFABRIC_SUGGEST=0`).

The ID in the path is a **ULID** — a time-sortable identifier unique to your run.
Every capture produces a fresh one, so capsule directories sort chronologically.

NovaFabric captures by injecting hooks into the subprocess through Python's
import system (a `sitecustomize.py` placed on `PYTHONPATH`). **No changes to your
code are required.** The hooks are removed automatically when the command
finishes.

### What was written

```
~/.novafabric/capsules/01HXAY7M5JZ8R7K4P9DPBYK2WX/
  capsule.yaml          ← run manifest: id, status, command, timing
  trace.jsonl           ← execution spans (OpenTelemetry-compatible)
  model-calls.jsonl     ← LLM API calls, one record each (OTel GenAI semconv)
  tool-calls.jsonl      ← tool invocations (MCP or plugin hooks)
  assets.jsonl          ← asset references declared by the run
  env.lock              ← frozen environment: Python, packages, OS, CPU
  redaction-proof.json  ← proof that the secret scan ran (required to validate)
  replay.yaml           ← replay constraints and policy
  replayability.json    ← what a strict mocked replay would serve or refuse
  file-effects.json     ← paths the workload's Python process opened for writing, with digests
  lineage.jsonl         ← lineage edges emitted by this run
  inputs/
  outputs/
    stdout.txt          ← only when the command printed something
    stderr.txt          ← only when it wrote to stderr
```

The capsule captures **both success and failure**. If your command exits
non-zero, the capsule is still written with `status: failure`, `exit_code: N`,
and an `error` block. A command killed by a signal is recorded with `status:
aborted` instead. NovaFabric's own exit code mirrors the wrapped command's
exit code, so it is safe to drop `nova capture` in front of any command in an
existing pipeline.

Take a look at a few of these files. `nova capture` printed a `run_id=` — use it,
or let the shell pick the most recent capsule:

```bash
# Either paste the run id nova printed …
RUN=~/.novafabric/capsules/01HXAY7M5JZ8R7K4P9DPBYK2WX

# … or take the newest one
RUN=~/.novafabric/capsules/$(ls -t ~/.novafabric/capsules/ | head -1)

# The manifest — run id, status, timing, command
cat "$RUN"/capsule.yaml

# What was printed
cat "$RUN"/outputs/stdout.txt

# Environment snapshot — Python version, installed packages, OS, hardware
cat "$RUN"/env.lock
```

Capsules are written under `~/.novafabric/capsules/` by default. Set
`NOVAFABRIC_CAPSULE_DIR` to put them somewhere else — if you do, use that path
here instead.

`env.lock` records the Python version, every installed package, safe
environment variables (secrets excluded), and OS / arch / CPU / memory (GPU
detection is not implemented — the `gpu` fields are always empty) — enough to reason about whether a run is reproducible on another
machine.

---

## Step 3: Validate the capsule

`nova validate` checks the capsule directory against its JSON schemas and
confirms all required files are present:

```bash
nova validate "$RUN"
# ✓ Valid capsule: 01HXAY7M5JZ8R7K4P9DPBYK2WX  status=success
```

Validation covers `capsule.yaml`, `env.lock`, `redaction-proof.json`, and
`lineage.jsonl`. A capsule **without** `redaction-proof.json` is invalid — the
secret scan must have run for the capsule to be trusted, and (as you will see in
Step 9) an unredacted capsule cannot be exported as evidence.

> **Running many captures on one machine?** An optional, opt-in **warm capture
> daemon** removes the per-run startup cost (`nova daemon start`, then `novacap
> <cmd>`). It is experimental and Linux-only; see the
> [warm capture daemon guide](warm-capture-daemon.md).

---

## Step 4: Capture a real LLM call

The `print` example produced an empty `model-calls.jsonl` because there were no
LLM API calls. Let's capture a real one. *(Skip this step if you don't have an
API key — the rest of the guide does not depend on it.)*

The `examples/minimal-agent-run/` directory in the repository contains a
ready-made example. The PyPI package does not include the repository's examples, so
clone it first; Steps 7 and 8 use the same checkout:

```bash
git clone https://github.com/MSKazemi/novafabric.git
cd novafabric
```

The script imports `novafabric`, so run it with a Python that has the package
installed: the virtual environment you `pip install`ed into, not a `uv tool` or pipx
install, which keeps the package in an environment of its own. If you have an
Anthropic API key:

```bash
export ANTHROPIC_API_KEY=sk-ant-...
pip install anthropic

python examples/minimal-agent-run/agent.py
```

This example uses the in-process `@agent` decorator (`novafabric.sdk.agent`), which writes
its **own** capsule to `examples/minimal-agent-run/capsule/<run_id>/` (one per call; the
script prints the path) — no `nova capture` wrapper
needed (see the [User guide: SDK decorator](user-guide.md#sdk-decorator-in-process-capture)).
If you do wrap it in `nova capture`, the model calls are filed into the decorator's capsule,
and the wrapper capsule's `model-calls.jsonl` stays empty.

After the run, look at the model-calls record:

```bash
cat examples/minimal-agent-run/capsule/<run_id>/model-calls.jsonl | python -m json.tool | head -40
```

You will see one JSON record per LLM call, following the
[OpenTelemetry GenAI semantic conventions](https://opentelemetry.io/docs/specs/semconv/gen-ai/):

```json
{
  "schema_version": "0.1.0",
  "gen_ai.system": "anthropic",
  "gen_ai.request.model": "claude-haiku-4-5-20251001",
  "gen_ai.request.max_tokens": 64,
  "gen_ai.request.messages": [...],
  "gen_ai.response.choices": [...],
  "gen_ai.response.finish_reasons": ["end_turn"],
  "gen_ai.usage.input_tokens": 22,
  "gen_ai.usage.output_tokens": 41,
  "status": "success",
  ...
}
```

This record is what `nova replay` uses to mock the call (Step 6), and what
`nova diff` aligns when comparing two runs (Step 7). Sampling parameters such as
`temperature`, `top_p`, and `seed` are captured when the call sets them (this example
sets only `max_tokens`). Of these three, the `exact` check reads only `seed`. That check
reports whether a byte-exact re-run would be possible and re-runs nothing.

### What NovaFabric captures automatically

NovaFabric installs capture hooks for the transports below. You do not configure
anything — if the library is installed, the hook fires:

| Transport | What gets captured |
|---|---|
| `openai` SDK | `chat.completions.create` calls |
| `anthropic` SDK | `messages.create` calls |
| `httpx` (sync and async) | Requests to known LLM API URLs |
| `httpx2` | Same, for clients built on `httpx2` (the `openai` 3.x default); only when it is installed |
| `requests` | Same URL classification as `httpx` |
| `aiohttp` | Async requests to known LLM API URLs |
| `urllib3` | Low-level requests; covers `boto3` / Bedrock |
| `mcp` SDK | Every `call_tool` invocation |

URL classification uses a **vendored registry** of known LLM provider hostnames
(OpenAI, Anthropic, Cohere, Together, Mistral, Replicate, the Hugging Face
Inference Providers router and Inference Endpoints, Google Gemini and Vertex AI,
AWS Bedrock, and Ollama on `localhost:11434`). Being listed is not a live validation: no
vendor API has been live-validated ([replay support matrix](architecture/replay-modes.md#support-matrix)). To cover private endpoints, supply
`~/.novafabric/url_registry.yaml`: it **replaces** the vendored registry rather than
extending it, so copy in the provider entries you still need. Third-party plugins can also register hooks via the
`novafabric.hooks` entry-point group.

If none of these libraries are installed, the capsule is still written — you get
environment, stdout/stderr, and timing.

---

## Step 5: Inspect the secret scan

Every capsule includes a record of its secret scan: which files were scanned,
with which rules, and what was redacted:

```bash
nova scan-secrets "$RUN"
```

A clean run prints:

```
✓ 01HXAY7M5JZ8R7K4P9DPBYK2WX: no findings
```

If findings were detected, `nova scan-secrets` lists each one (with a severity
badge); add `--fail-on <severity>` to exit non-zero above a threshold, or
`--json` to print the full `redaction-proof.json` for scripting. The
`redaction-proof.json` file itself records that the scan ran, which files were
checked, and how many findings were found. If a secret is detected, it is
redacted **in place** as `[REDACTED:rule-id]` before the capsule is finalized.
Every file in the capsule is scanned, including `outputs/stdout.txt`, `env.lock`
and the manifest, and a final pass rescans the finished capsule before it is
digested and sealed. The proof is generated on every capture. It records what the
scanner did, not a guarantee: the scan is rule-based, so a secret in a format no
rule knows is not found.

---

## Step 6: Replay the capsule (read-only inspection)

`nova replay --mode` takes five values. The two **replay modes**, `mocked` and the
**experimental** `intervention` (counterfactual root-cause analysis), re-execute the
workload with external calls controlled. The three **capsule checks**, `forensic`,
`exact` and `semantic`, execute nothing (see the table below). We'll start with the
safest, **forensic**, which reads the capsule without re-executing anything:

```bash
nova replay "$RUN" --mode forensic
```

Forensic mode reads and returns the manifest, traces, and model calls directly
from the capsule directory. **No subprocess is launched and no network calls are
made** — this is the safe way to inspect a run handed to you by a colleague or
pulled from a CI artifact store.

Results are written to `$NOVAFABRIC_HOME/replays/<replay-ulid>/replay_result.yaml`
(default `~/.novafabric/replays/`; pass `--output-dir` to choose). Up to v0.106.0 they
went under the current directory instead. A forensic replay writes only that result.
A `mocked` replay (and the experimental `intervention` mode) also writes a replay
capsule into its result directory, so `nova diff <capsule> <replay-dir>` compares a run
with its replay (experimental, since v0.109.0); to compare two executions, capture the
run again and `nova diff` the two capsules.

The other modes each answer a different question:

| Mode | Re-executes? | Network? | Use it for |
|---|---|---|---|
| `forensic` | No | No | Audit / post-incident inspection |
| `mocked` | Yes | OpenAI/Anthropic model replies (sync or async, streamed or not; Anthropic: experimental, tested mostly against a stand-in SDK) and MCP tool results served from the capsule; experimentally also other registered model hosts, `record.tool` functions and framework tools through the adapters; anything else runs live; fails closed on divergence | CI / regression |
| `semantic` | No | No | Text-similarity score (0.0–1.0) over the capsule's *recorded* responses |
| `exact` | No | No | Eligibility check for a byte-exact re-run (deterministic env, seeds) |
| `intervention` (experimental) | Yes, mocked semantics | No | Counterfactual root-cause: substitute one captured event per an `InterventionSpec` and see whether the outcome flips |

NovaFabric deliberately does **not** claim byte-exact replay of remote LLM calls
— that is why `semantic` mode exists. `intervention` mode is what
`nova diagnose --intervene` / `--search-root-cause` use under the hood to test
a failure hypothesis rather than just rank it — see
[User guide: replay](user-guide.md) for the details of each mode.

---

## Step 7: Detect regressions with diff

Steps 7 and 8 use scripts from the repository. Run both from the checkout you made in
Step 4 (if you skipped that step, clone it now):

```bash
git clone https://github.com/MSKazemi/novafabric.git
cd novafabric
```

Capture two runs of the same command with a controlled difference, then let
NovaFabric show you what changed **structurally** — no reading log files:

```bash
# Capture a baseline
AGENT_MODE=baseline nova capture \
  --output-dir examples/replay-and-diff/runs \
  python examples/replay-and-diff/agent.py

# Capture a regressed variant
AGENT_MODE=regressed nova capture \
  --output-dir examples/replay-and-diff/runs \
  python examples/replay-and-diff/agent.py

# Compare them
set -- examples/replay-and-diff/runs/*/   # $1 = baseline, $2 = regressed (bash and zsh)
nova diff "$1" "$2"
```

Output:

```
Diff: 01HX... → 01HY...
  changed=1  added=0  removed=0
  First divergence: none in model or tool calls

Outputs:
  ~ outputs/stdout.txt
```

`nova diff` aligns model calls, tool calls, and outputs between the two capsules,
so a `score: 0.85` → `score: 0.62` regression in stdout is detected structurally.

To use this as a **CI gate**:

```bash
nova diff "$1" "$2" --assert-no-regressions
# exits 1 if any regression is detected
```

This is the single most common production use of NovaFabric: wire
`nova diff --assert-no-regressions` into CI so a "worked yesterday, fails today"
agent fails the build with a portable capsule attached as evidence.

---

## Step 8: Query the lineage graph

Every captured run writes `lineage.jsonl` into the capsule directory, recording
which assets the run consumed and what it produced. NovaFabric also indexes these
edges into a local SQLite graph as it captures.

The `examples/lineage-chain/` example captures three runs that all depend on the
same upstream dataset:

```bash
RUNS=examples/lineage-chain/runs

nova capture --output-dir $RUNS python examples/lineage-chain/step.py train-v1
nova capture --output-dir $RUNS python examples/lineage-chain/step.py eval-v1
nova capture --output-dir $RUNS python examples/lineage-chain/step.py promote-v1
```

Now query the graph.

**Blast radius** — *"If this dataset changes, which runs must I re-evaluate?"*

```bash
nova lineage blast-radius local:datasets/training-set@1.0.0
```

```
Blast radius of local:datasets/training-set@1.0.0
├── run:01K…
├── run:01K…
└── run:01K…
```

One `run:` line per capture (train-v1, eval-v1, promote-v1); the output names runs by
id only.

**Provenance** — *"What did this specific run depend on?"*

```bash
nova lineage provenance <run-id>
```

If you ever lose the local SQLite index, rebuild it from the capsule contents:

```bash
nova lineage import examples/lineage-chain/runs/
```

The lineage graph written by capture is **derivable** from the `lineage.jsonl` files.
The database file also holds the asset registry, which is not: back it up with
`nova backup create`, or [stop the server before you copy the file](ops/backup-restore.md#copy-or-replace-the-registry-file).
NovaFabric can also
emit these as OpenLineage 2.0.2 events (START / COMPLETE / FAIL) to Marquez,
Atlan, or OpenMetadata; see [User guide: lineage](user-guide.md).

---

## Step 9: Export a signed Evidence Bundle

When you need portable, tamper-evident proof of what a run did — for a colleague,
an archive, or an auditor — export the capsule as a signed **Evidence Bundle**:

```bash
nova init   # creates the signing key; safe to re-run, an existing key is kept
nova export-evidence "$RUN" --output bundle.zip --key ~/.novafabric/keys/signing_key.pem
```

`--key` is required (the CLI errors with a clear message if it's omitted) — it
points at the Ed25519 private key that `nova init` writes. You can instead generate
an Ed25519 PEM with any tool, e.g. `openssl genpkey -algorithm ed25519 -out key.pem`.
Without the OPA binary installed, the export also prints a `warning:` line that policy
gates are disabled; the bundle is still written.

An Evidence Bundle is a signed, self-contained ZIP: a copy of the capsule, its
lineage edges, the JSON schemas, **Ed25519**-signed in-toto DSSE attestations, and
a `manifest.json` with a SHA-256 for every file plus the verification recipe
([full list](architecture/sealing-and-verification.md#what-is-in-the-bundle)). An auditor can check it offline,
air-gapped, years later: `sha256sum` plus an ed25519 verifier check the listed files' digests and
the signatures with no NovaFabric runtime. That alone does not show that no file was added or the
manifest edited; `nova verify bundle.zip` does.

A capsule can only be exported if its secret scan ran and produced a
`redaction-proof.json` (Step 5) — you cannot ship evidence that was never
checked for leaked secrets.

See [User guide: export-evidence](user-guide.md#nova-export-evidence) for the
full bundle layout and the offline verification procedure.

> **Experimental — cryptographic sealing (NovaSeal).** Beyond ed25519 Evidence
> Bundles, NovaFabric ships an **experimental, opt-in** in-process sealing core
> (v0.10+): DSSE ECDSA P-256 signatures, opt-in RFC 3161 trusted
> timestamps, and an append-only Merkle log, verified with `nova verify`
> (`signature_ok` / `timestamp_ok` / `log_integrity_ok` / `identity_trust`), driven
> by an optional `~/.novafabric/novaseal.yaml`. Its interfaces may change before the
> v1.0 schema freeze; the dedicated, hardened NovaSeal signing *service* (network
> service, qualified timestamps, Sigstore-keyless by default — ADR-0041)
> remains **planned**. For portable proof with the most stable surface today,
> use the **Evidence Bundle** above. Sealing is fully opt-in: without a
> `novaseal.yaml`, capture and export behave exactly as in Steps 2–8.

### Optional: seal your captures with a local identity

Run Capsules can be sealed and verified. To turn that on for this machine, run one
command (experimental, ADR-0301; since v0.105.0 — on earlier versions you write
`novaseal.yaml` by hand as described in
[NovaSeal configuration](novaseal-configuration.md)):

```bash
nova seal init
```

It creates a dedicated signing key, a local seal CA and a certificate under
`~/.novafabric/keys/novaseal/` (private keys mode 600), and writes
`~/.novafabric/novaseal.yaml`. It works offline: no timestamp authority is
configured and nothing is contacted. From then on `nova capture` seals new capsules:

```bash
nova capture python my_agent.py
nova verify ~/.novafabric/capsules/<run-id>/
#   Signer identity: SELF-ASSERTED local key (identity_trust=self-asserted)
#   signature_ok=True, timestamp_ok=None, log_integrity_ok=True, ...
```

What this does and does not prove:

- **self-asserted** — the capsule has not changed since the holder of this key signed
  it. The key is not bound to you, your organisation or your machine by anyone else.
- `timestamp_ok=None` — there is no trusted time. Add `tsa_url` to `novaseal.yaml` to
  opt in to RFC 3161 timestamps (this contacts that TSA on every sealed capture).
- `nova verify --ca-bundle ~/.novafabric/keys/novaseal/ca.crt.pem <capsule>` reports
  `local-ca-pinned`: continuity with this installation, still not an external
  identity. For an identity someone else vouches for, use an operator CA or a KMS
  profile — see [NovaSeal configuration](novaseal-configuration.md).

Rotate the key with `nova seal init --force` (the old key is archived, the same CA
issues the new certificate). If sealing fails during a capture, the capture still
completes and prints a warning; the capsule is simply not sealed.

---

## Where to go next

You now have a captured run, a validated capsule, a real LLM call recorded in
GenAI semconv, a forensic replay, a CI-gateable diff, a lineage query, and a
signed Evidence Bundle. The [user guide](user-guide.md) covers every shipped
`nova` command in detail.

A few directions to explore:

| You want to... | Where to go |
|---|---|
| Capture without wrapping in a subprocess (decorator pattern) | [User guide: SDK decorator](user-guide.md#sdk-decorator-in-process-capture) |
| Capture an MCP-using agent (Claude Desktop, Cursor) | [User guide: mcp-proxy](user-guide.md#nova-mcp-proxy-experimental) |
| Capture non-Python LLM clients (Node.js, Go, Claude Code) | [User guide: api-proxy](user-guide.md#nova-api-proxy-experimental) |
| Run inside a Docker container, Kubernetes, or Slurm | [User guide: runners](user-guide.md#runners) |
| Build a signed Evidence Bundle | [User guide: export-evidence](user-guide.md#nova-export-evidence) |
| Register and lifecycle-manage AI assets (eval-gated promotion) | [User guide: asset registry](user-guide.md#asset-registry) |
| Gate promotion with OPA/Rego policy and maker-checker approval | [CLI reference: nova promote](cli-reference.md#nova-promote) |
| Browse capsules in a local web dashboard | [User guide: nova serve](user-guide.md#nova-serve-experimental) |
| Build your first `nova capture` command in the dashboard (copy-only, shown while it has no runs; experimental) | [Dashboard: first-run guide](dashboard.md#first-run-guide-and-capture-command-builder-experimental) |
| Hands-on tour of every capability (proxies, providers, KG, compliance) | [tutorials/feature-tour.md](tutorials/feature-tour.md) |
| Prove supply-chain provenance & eval integrity (dataset cards, contamination checks, SLSA-for-ML, OTel export) | [feature tour §17](tutorials/feature-tour.md#17-prove-supply-chain-provenance--eval-integrity) |
| Group runs into multi-turn sessions and replay them in order (experimental) | [CLI reference: nova session](cli-reference.md#nova-session-experimental-adr-0122) |
| Version prompts as immutable registry assets + deployment labels (experimental) | [CLI reference: nova prompt](cli-reference.md#prompt-versioning-commands-experimental-adr-0112) |
| Query cost / tokens / scores offline over your capsules (experimental) | [CLI reference: nova query](cli-reference.md#nova-query-experimental-adr-0129) |
| Attribute a failed run to its most likely cause, then replay-prove the hypothesis (experimental) | `nova diagnose <run-id> --search-root-cause` |
| Export EU AI Act / ISO 42001 / NIST / GPAI compliance evidence (experimental) | `nova export-compliance --help`, [docs/concepts.md](concepts.md#evidence-bundle) |
| Everything that shipped experimental in v0.59, in one list | [User guide: v0.59 summary](user-guide.md#what-shipped-experimental-in-v059) |
| Why NovaFabric — plain-English value guide | [tutorials/why-novafabric.md](tutorials/why-novafabric.md) |
| How capture works under the hood | [tutorials/how-capture-works.md](tutorials/how-capture-works.md) |
| Capturing multi-agent systems | [tutorials/multi-agent-capture.md](tutorials/multi-agent-capture.md) |
| NovaFabric vs Langfuse (complementary, not competing) | [tutorials/novafabric-vs-langfuse.md](tutorials/novafabric-vs-langfuse.md) |
| The five primitives and the capsule format | [docs/concepts.md](concepts.md) |
| What's shipped vs planned | [ROADMAP.md](../ROADMAP.md) |
