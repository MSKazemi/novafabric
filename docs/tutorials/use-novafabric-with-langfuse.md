# Use NovaFabric next to Langfuse

**Status: experimental.** The export is a Python API; there is no `nova` command for it. The steps
below were run on Linux from a source checkout against a mock model and a local stand-in receiver,
**not against Langfuse**. The export they use was tested on 2026-12-24 against a self-hosted Langfuse
4.104.0, with [a script](../../integrations/langfuse/README.md). Langfuse Cloud has not been tested.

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

`nova verify` needs no server. It reports the signature, log inclusion and per-file digests as OK,
the signer as self-asserted, no trusted time, and completeness as unknown.

## 4. Export and read what was sent

```bash
python examples/langfuse-export/export_run.py "$CAPSULE" http://127.0.0.1:4318/v1/traces
python -m json.tool "$DEMO/sent.json"
```

The first command prints a line like this:

```text
status=accepted spans_sent=2 seal_status=valid run_id=01MAHSTYA9ADZD4P595Q7WZGK9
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

The export refuses and sends nothing, and `nova verify` exits 1, naming `model-calls.jsonl`:

```text
refused: the capsule seal does not verify or does not cover its records; not exporting it
```

This protects only a sealed capsule. An unsealed one is exported and reports `seal_status=absent`.

Stop the two servers with `kill %1 %2`.

## 6. Point it at Langfuse

For an `https` endpoint the same script adds the headers of the
[export guide](../integrations/langfuse.md). Check the URL for your region or server, and use a test
project. This command has not been run, against Langfuse Cloud or another server.

```bash
export LANGFUSE_SECRET_KEY=...   # from your project settings; do not commit it
export LANGFUSE_PROJECT_ID=...
python examples/langfuse-export/export_run.py "$CAPSULE" \
  https://cloud.langfuse.com/api/public/otel/v1/traces
```

The script sends no key over plain `http`, so for a Langfuse on this machine use the Python call in the
guide.

In our test, Langfuse's API gave the run back as one trace with its calls below it, and merged a
request that was sent twice. If your agent already sends the same run to that project through
Langfuse's own instrumentation, each call appears twice.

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
