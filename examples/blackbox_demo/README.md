# BlackBox Recorder Demo

Five-minute demo of the NovaFabric capture → validate → scan-secrets → replay
→ diff → lineage → verify pipeline.

No cloud account, no live model API key, no Kubernetes cluster required.

> **Start with the canonical tutorial:
> [EvidenceLab](../evidence_lab/README.md)** (`examples/evidence_lab/README.md`). It is
> the maintained, tested walkthrough of capturing, inspecting and verifying a run.
>
> This is the **legacy** demo, kept as a **works today** command-line smoke tour of the
> `nova` pipeline (capture, validate, scan, replay, diff, lineage, verify) against a
> mock model server. It is not a proof of any claim about evidence quality or agent
> behavior, and the per-command status labels below are **experimental**.

---

## What it shows

An AI agent reviews a payment service configuration. The **bad run** recommends
disabling rate-limiting (risky). The **fixed run** recommends reducing
`max_connections` instead (safe). NovaFabric captures both runs, diffs the
behavior change, and verifies both cryptographic seals when configured. The model replies
are selected fixtures, not independently reasoned model outcomes.

| Capability | Command | Status |
|---|---|---|
| Capture | `nova capture` | experimental |
| Validate | `nova validate` | experimental |
| Scan secrets | `nova scan-secrets` | experimental |
| Replay forensic | `nova replay --mode forensic` | experimental |
| Diff | `nova diff` | experimental |
| Lineage provenance | `nova lineage provenance` | experimental |
| Verify seal | `nova verify` | experimental (needs NovaSeal config) |

---

## Quick start

### Prerequisites

Install NovaFabric (dev install includes `openai`):

```sh
pip install novafabric openai
# or in the repo:
uv sync
```

Initialize local signing for `nova verify` (one-time, in a disposable demo home):

```sh
export NOVAFABRIC_HOME="$(mktemp -d)"
nova seal init --home "$NOVAFABRIC_HOME"
```

Keep this environment for the signed demo. No timestamping service is required for
local verification. Step 8 checks the seals only when **both** capsules were sealed at
capture; otherwise it prints `NOT_EVALUATED`, which is not a pass. Set `REQUIRE_VERIFIED=1`
to make the demo fail unless both seals were checked and passed, or `SKIP_VERIFY=1` to
skip the check explicitly. A passing check shows the capsule is unchanged since sealing;
a local signature is self-asserted, and it says nothing about whether the agent's
decision was right or every operation was captured. Lineage is informational until
consumed assets are registered.

### Run the automated demo

From the repo root:

```sh
cd /path/to/novafabric
sh examples/blackbox_demo/run_demo.sh

# Explicitly skip signature verification (not an integrity proof):
SKIP_VERIFY=1 sh examples/blackbox_demo/run_demo.sh
```

The script writes capsules where `nova capture` does by default
(`$NOVAFABRIC_CAPSULE_DIR`, else `$NOVAFABRIC_HOME/capsules`, else
`~/.novafabric/capsules`), passing that directory to `nova capture --output-dir`
and reading the capsule path from the printed `run_id=`. Other knobs:
`PYTHON` (interpreter, default `python3`), `DEMO_PORT` (mock server port;
the automated runner uses an ephemeral port by default), `NOVA` (the `nova` executable).
The standalone server retains port 9099 by default. Use separate working directories
and disposable NovaFabric homes for concurrent demos; output files are local to the
working directory.

The script:
1. Starts `mock_llm_server.py` in the background (killed on exit)
2. Captures the bad run and validates the capsule
3. Scans for secrets and replays forensically
4. Captures the fixed run and diffs the two capsules
5. Queries lineage provenance
6. Verifies both cryptographic seals (unless `SKIP_VERIFY=1`); a failed capture,
   validation, scan or requested verification stops the demo.

### Manual walkthrough

Terminal 1 — start the mock server:

```sh
python examples/blackbox_demo/mock_llm_server.py
# mock_llm: SYNTHETIC fixture listening on http://127.0.0.1:9099
```

Terminal 2 — run the steps:

```sh
export OPENAI_API_KEY=sk-demo-no-key-needed
export OPENAI_BASE_URL=http://127.0.0.1:9099

nova capture -- python examples/blackbox_demo/agent.py --mode bad
# prints: ✓ Capsule written: <capsule dir>/<run_id>  (run_id=<run_id>)
# <capsule dir> is $NOVAFABRIC_CAPSULE_DIR if set, else $NOVAFABRIC_HOME/capsules,
# else ~/.novafabric/capsules
BAD_RUN=~/.novafabric/capsules/<run_id-from-output>

nova validate $BAD_RUN
nova scan-secrets $BAD_RUN
nova replay $BAD_RUN --mode forensic

nova capture -- python examples/blackbox_demo/agent.py --mode fixed
FIXED_RUN=~/.novafabric/capsules/<run_id-from-output>

nova diff $BAD_RUN $FIXED_RUN
nova lineage provenance $(basename $BAD_RUN)
nova verify $BAD_RUN      # needs a capsule sealed at capture (run `nova seal init` first); verifying is offline
```

---

## Files

| File | Purpose |
|---|---|
| `agent.py` | Demo agent — reads config, calls mock model, writes `outputs/decision.json` |
| `mock_llm_server.py` | Fake OpenAI-compatible server on `http://127.0.0.1:9099` |
| `run_demo.sh` | Automated end-to-end script (exits 0 only when requested steps succeed) |
| `capsule_path.sh` | Helper `run_demo.sh` sources: capsule path from `nova capture` output |
| `fixtures/service.yaml` | Fake service config (no real values) |
| `fixtures/prompt.txt` | System prompt for the agent |
| `fixtures/fake_api_key.txt` | Deliberately fake API key placeholder (not read by `agent.py`, so it never reaches a capsule) |
| `expected/bad_decision.json` | Expected `decision.json` for bad run |
| `expected/fixed_decision.json` | Expected `decision.json` for fixed run |

---

## Mode selection

The mock server selects the response based on the `X-Demo-Mode` request header
sent by `agent.py`:

- `X-Demo-Mode: bad` → "disable_rate_limiting" (risky)
- `X-Demo-Mode: fixed` → "reduce_max_connections" (safe)

No real LLM or real API key is required. The fixture server uses loopback. An ambient
NovaSeal configuration can enable external timestamping; use a disposable home for
an offline demo.

Two already-exported variables override the disposable home: `NOVAFABRIC_CAPSULE_DIR`
sends the capsules to that directory instead, and `NOVAFABRIC_SEAL_CONFIG` can select a
seal configuration with a `tsa_url`, which contacts a timestamping service. Unset both
(`unset NOVAFABRIC_CAPSULE_DIR NOVAFABRIC_SEAL_CONFIG`) before an offline demo.

---

## Lineage note

`nova lineage provenance` returns results only when the consumed assets are
registered in the local registry. The demo runs do not pre-register assets, so
the provenance query returns "no results" — this is expected. To see populated
lineage, register the assets the run consumed. `nova register` takes an asset
*spec* YAML, not a raw file, and `nova suggest-register` drafts those specs from a
capsule's evidence for you to review:

```sh
nova capture -- python examples/blackbox_demo/agent.py --mode bad
nova suggest-register --draft-only --output-dir drafts/ <run_id>
nova register drafts/<spec>.yaml        # each draft you accept
nova lineage provenance <run_id>
```

---

## Related

- Demo design: `design/publications/demos/black-box-recorder-5-minute-demo.md` (private — maintainers only)
- CLI reference: `docs/cli-reference.md`
- Architecture: `design/architecture/README.md` (private; the published map is [docs/architecture.md](../../docs/architecture.md))
