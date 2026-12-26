# Use NovaFabric next to Langfuse

**Status: experimental.** The export is a Python API; there is no `nova` command for it. The steps
below were run on Linux from a source checkout against a mock model and a local stand-in receiver.
Step 6 was also run on 2026-12-24 against a self-hosted Langfuse 4.104.0, which showed the same two
spans and no prompt text. Langfuse Cloud has not been tested.

In about five minutes, with no API key and no paid tokens, you capture one agent run as a sealed
Run Capsule, send its call metadata over OTLP/HTTP, and read exactly what left the machine.

```mermaid
flowchart LR
  A[Your agent] -->|nova capture| C[Run Capsule on your disk]
  C -->|nova verify| V[Seal check, offline]
  C -->|export_capsule, only when you call it| R[OTLP/HTTP traces endpoint]
  R -.->|tested with self-hosted 4.104.0| L[Langfuse]
```

This is not an official Langfuse integration, and Langfuse does not endorse it. Where each tool is
the better choice: [NovaFabric vs Langfuse](novafabric-vs-langfuse.md).

## Before you start

A clone of the repository with its environment (`uv sync --all-extras`); the demo uses the `openai`
package and the mock model server from [`examples/blackbox_demo/`](../../examples/blackbox_demo/).
Activate the environment (`source .venv/bin/activate`) and stay in the repository root.

## What works today

Everything here is experimental.

| Part | Where it is | Tested against Langfuse |
|---|---|---|
| Capture, seal and verify a run | released | not involved |
| `export_capsule`: send one run's call metadata | released, since v0.121.0 | self-hosted 4.104.0 |
| Retry queue and delivery receipt | released, since v0.124.0 | self-hosted 4.104.0 |
| Prompt version from Langfuse SDK spans | released, since v0.124.0 | SDK 5.3.0, self-hosted 4.104.0 |
| Scores from an exported file | released, since v0.124.0 | self-hosted 4.104.0 |
| The example scripts used below | source checkout only | see step 6 |

The Langfuse tests ran on 2026-12-24 with NovaFabric built from source, not with a released package.
Without Langfuse, steps 1 to 6 were also run with the package code of v0.122.0; step 7 needs
v0.124.0 or later.

**Not tested:** Langfuse Cloud, any other Langfuse version, macOS and Windows.

## 1. Set up a throwaway home

This keeps demo capsules and signing keys away from your own `~/.novafabric`.

```bash
unset NOVAFABRIC_CAPSULE_DIR
export DEMO=$(mktemp -d)
export NOVAFABRIC_HOME=$DEMO/home
nova seal init --home "$NOVAFABRIC_HOME"
```

The signing identity is self-asserted: a seal shows that the holder of this key signed, not who
that is.

## 2. Start the two local servers

```bash
python examples/blackbox_demo/mock_llm_server.py &          # a mock model on port 9099
python examples/langfuse-export/local_receiver.py "$DEMO/sent.json" &   # NOT Langfuse, port 4318
```

## 3. Capture one run and verify it

```bash
OPENAI_BASE_URL=http://127.0.0.1:9099 OPENAI_API_KEY=sk-demo-no-key-needed \
  nova capture --output-dir "$DEMO/runs" -- python examples/blackbox_demo/agent.py --mode bad
export CAPSULE=$(ls -d "$DEMO"/runs/*)
nova verify "$CAPSULE"
```

`nova verify` needs no server. Its output, shortened:

```text
  ✓ Signature (DSSE ECDSA P-256): OK
  ⊘ Timestamp (RFC 3161): NOT PRESENT (no tsa_url configured, or TSA unavailable) — no trusted time
  ✓ Merkle log inclusion: OK
  ✓ Manifest binding (capsule.yaml == signed payload): OK
  ✓ Evidence binding (per-file sha256): OK
  Signer identity: SELF-ASSERTED local key (identity_trust=self-asserted)
  ⊘ Completeness: UNKNOWN — a seal does not show that every event of the run was recorded
```

## 4. Export and read what was sent

```bash
python examples/langfuse-export/export_run.py "$CAPSULE" http://127.0.0.1:4318/v1/traces
python -m json.tool "$DEMO/sent.json"
```

The first command prints a line like this:

```text
status=accepted spans_sent=2 seal_status=valid run_id=01MAKT38RRFMDBG8Q074FF71TT
```

The two spans are a root `invoke_agent` span and one `chat` span with the model name, 80 input
tokens, 30 output tokens and the finish reason. The prompt is in the capsule but not in the request:

```bash
grep -c payment-gateway "$CAPSULE/model-calls.jsonl"   # 1
grep -c payment-gateway "$DEMO/sent.json"              # 0
```

`accepted` means the endpoint answered with success, not that it stored anything.

## 5. Change the record and try again

```bash
cp -r "$CAPSULE" "$DEMO/tampered"
sed -i 's/"gen_ai.usage.output_tokens":30/"gen_ai.usage.output_tokens":3/' \
  "$DEMO/tampered/model-calls.jsonl"
python examples/langfuse-export/export_run.py "$DEMO/tampered" http://127.0.0.1:4318/v1/traces
nova verify "$DEMO/tampered"
```

The export refuses and sends nothing:

```text
refused: the capsule seal does not verify or does not cover its records; not exporting it
```

`nova verify` exits 1 and names the changed file:

```text
  ✗ Evidence binding (per-file sha256): FAIL
    modified: model-calls.jsonl
```

This protects only a sealed capsule. An unsealed one is exported and reports `seal_status=absent`.

Stop the two servers with `kill %1 %2`.

## 6. Point it at Langfuse

Use a test project, and take the key and project id from its settings. Do not commit them.

```bash
export LANGFUSE_SECRET_KEY=...
export LANGFUSE_PROJECT_ID=...
```

**A Langfuse on this machine.** Plain `http` is allowed only to this machine. The project id is the
user name here, so Langfuse refuses a key of another project.

```bash
export LANGFUSE_BASE_URL=http://127.0.0.1:3000
python - <<'PY'
import base64
import os

from novafabric.interop.otlp_export import export_capsule

pair = f"{os.environ['LANGFUSE_PROJECT_ID']}:{os.environ['LANGFUSE_SECRET_KEY']}"
result = export_capsule(
    os.environ["CAPSULE"],
    os.environ["LANGFUSE_BASE_URL"] + "/api/public/otel/v1/traces",
    headers={
        "Authorization": "Basic " + base64.b64encode(pair.encode()).decode(),
        "x-langfuse-ingestion-version": "4",
    },
)
print(result.status, result.spans_sent)
PY
```

The block prints `accepted 2`. It was run against a self-hosted Langfuse 4.104.0 on 2026-12-24; with a
wrong key it printed `rejected 2`. A wider [live check](../../integrations/langfuse/README.md) is in the
repository.

**Langfuse Cloud, or a server with `https`.** Not tested, and this command has not been run. Check the
URL for your region:

```bash
python examples/langfuse-export/export_run.py "$CAPSULE" \
  https://cloud.langfuse.com/api/public/otel/v1/traces
```

The script adds the headers of the [export guide](../integrations/langfuse.md) and sends no key over
plain `http`.

In our test, Langfuse's API gave the run back as one trace with its calls below it, and merged a
request that was sent twice. If your agent already sends the same run to that project through
Langfuse's own instrumentation, each call appears twice.

## 7. The other way: a span from the Langfuse SDK

This reads a **made-up** span, shaped like those of Langfuse's Python SDK 5.3.0, into a capsule. It
needs no server.

```bash
python - <<'PY'
import json
import os
from pathlib import Path

from novafabric.otel import ingest_otlp_json, write_ingest_capsule

spans = json.loads(Path("examples/langfuse-demo/langfuse-sdk-spans.json").read_text())
capsule = write_ingest_capsule(ingest_otlp_json(spans), Path(os.environ["DEMO"]) / "imported")
call = json.loads((capsule / "model-calls.jsonl").read_text())
print(call["gen_ai.request.model"], call["gen_ai.usage.input_tokens"], call["gen_ai.usage.output_tokens"])
print(call["otlp.unmapped"])
PY
grep -rc MUST-BE-WITHHELD "$DEMO/imported" | grep -v ':0$' || echo "no message content"
```

```text
synthetic-model 12 7
{'langfuse.observation.prompt.name': 'movie-critic', 'langfuse.observation.prompt.version': 3}
no message content
```

The model, tokens and prompt version are what the sender wrote; the made-up prompt and answer are not
stored. This call does not seal the capsule; the [incident tutorial](incident-to-evidence.md) shows how
to import and seal in one step.

### Captured and imported runs are not the same

| | Captured with `nova capture` | Imported from spans |
|---|---|---|
| Who recorded it | NovaFabric, during the run | the sender; NovaFabric did not see the run |
| Prompts and responses | yes, by default | withheld |
| `nova replay --mode forensic` (reads, runs nothing) | yes | yes |
| `nova replay --mode mocked` (runs the agent again on recorded answers) | yes, if every call was recorded | **no**: refused with `CapsuleNotReplayable` |

The [incident tutorial](incident-to-evidence.md#4-replay) shows both kinds of replay.

## If your agent already uses Langfuse's SDK

Run it under `nova capture` as it is. You get the Langfuse trace you had, and a Run Capsule on
your disk with the model calls of the same run. The capsule is sealed only if you have turned
sealing on with `nova seal init` ([step 1](#1-set-up-a-throwaway-home)). No connector and no change
to the Langfuse code is needed. The two records do not point at each other, and Langfuse's SDK goes
on sending content to Langfuse as before.

This needs a Langfuse to show anything, so it is not one of the steps above. The
[live check](../../integrations/langfuse/README.md#one-run-both-tools) starts one in Docker, runs a
[tiny agent](../../integrations/langfuse/live/coexist.py) both ways and compares the two records.

## What each side holds

| | Run Capsule (your disk) | What the export sends |
|---|---|---|
| Model names, token counts, times, tool names | yes | yes |
| Prompts, responses, MCP tool arguments and results | yes, by default, after secret redaction | no |
| Arguments and results of `record.tool` and framework tools | only with `NOVA_CAPTURE_LEVEL=forensic` or `air_gapped` | no |
| Files, environment, seal material | yes | no |
| Can be verified offline | yes, when sealed | no: the spans are not evidence |

Names are still your data: a tool or agent name that mentions a customer is sent as written.

## Limits

- Nothing is exported automatically; you call it for each capsule.
- The export sends no scores, sessions, prompts or datasets, and reads nothing back.
- The other way, two things can be imported, both by a call of yours (experimental):
  [scores from a file](../integrations/langfuse.md#read-an-exported-score-file) you exported, and
  spans of the Langfuse SDK, with
  [the prompt version they name](../integrations/langfuse.md#which-langfuse-prompt-a-run-used).
- The receiver stands in for the HTTP exchange only. It does not check the request the way
  Langfuse would.

## Troubleshooting

| You see | Meaning |
|---|---|
| `Address already in use` | Port 9099 or 4318 is taken. Stop the other process, or pass `--port` to the receiver (`DEMO_PORT` for the mock model) and change the URL to match. |
| `status=unreachable` | No connection. Check that the receiver is running and the URL is right. |
| `status=rejected` | The endpoint answered with another HTTP status, for example 401. Check the key, project id and region. |
| `status=retryable` | HTTP 429, 502, 503 or 504. Try later, or use the [retry queue](../integrations/langfuse.md#retry-queue-and-receipt). |
| `refused: ... must use https` | Plain `http` is allowed only to this machine. |

A network that needs a proxy is not supported yet: proxy variables are not read. Retry, receipts and
the full list of status values are in the [export guide](../integrations/langfuse.md).

## Clean up and next steps

`rm -r "$DEMO"` removes the capsules, the signing key and everything else these steps wrote. If you
set `NOVAFABRIC_HOME` before, set it again.

- See the failure cases (receiver down, lost answer, wrong key, altered record) in one offline
  command: [the offline demo](../../examples/langfuse-demo/README.md).
- Add retry and a receipt: [the export guide](../integrations/langfuse.md#retry-queue-and-receipt).
- Decide which tool fits: [NovaFabric vs Langfuse](novafabric-vs-langfuse.md).
