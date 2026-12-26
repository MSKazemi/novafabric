# From an incident to verifiable evidence, and what you can replay

**Status: experimental** (`nova incident` and OTLP trace ingest are experimental). The steps below
were run on Linux from a source checkout, with a synthetic agent, a mock model on this machine and a
hand-written trace. No API key, no network beyond loopback, no server.

Something went wrong in a run. You want to keep what you have, show later that it was not changed,
and replay as much as the record allows. Start from what exists:

| What you have | What you can keep | Replay |
|---|---|---|
| A Run Capsule (the run was captured) | The capsule, sealed if a signing profile existed at capture | `forensic`; `mocked`, when the capsule records a command and the calls |
| Only an OTLP/JSON trace | A capsule imported from the spans: names, token counts, times, outcome. Message content is withheld by default | `forensic`. **`mocked` is refused:** there is no command to run |
| Neither | Nothing to seal. A trace or log you did not keep cannot be rebuilt | none |

NovaFabric does not fetch or read a Langfuse trace export. The trace route takes OTLP/JSON
(`resourceSpans`), for example what your application's OpenTelemetry exporter sends. Langfuse documents
its file exports as [CSV, JSON, JSONL and
Parquet](https://langfuse.com/docs/api-and-data-platform/features/export-to-blob-storage), not as OTLP, so
this route cannot read them. Nothing here starts on its own: a person runs each step.

## Before you start

A clone of the repository with its environment (`uv sync --all-extras`), and `openssl`. Activate the
environment (`source .venv/bin/activate`) and stay in one shell, in the repository root.

## 1. A throwaway home and a signing identity

```bash
export REPO=$PWD DEMO=$(mktemp -d)
export NOVAFABRIC_HOME=$DEMO/home
unset NOVAFABRIC_CAPSULE_DIR NOVA_CAPTURE_LEVEL NOVAFABRIC_EVIDENCE_TRUSTED_KEYS
nova seal init --home "$NOVAFABRIC_HOME"
cd "$DEMO"
```

## 2. The run that was captured

The fixture agent reviews a service configuration and the mock model gives it unsafe advice: turn
rate limiting off. The run itself succeeds; the incident is what it recommended.

```bash
DEMO_PORT=0 DEMO_READY_FILE=$DEMO/ready python "$REPO/examples/blackbox_demo/mock_llm_server.py" &
MOCK=$!
for _ in $(seq 100); do [ -f "$DEMO/ready" ] && break; sleep 0.1; done
export OPENAI_BASE_URL=http://127.0.0.1:$(cat "$DEMO/ready") OPENAI_API_KEY=sk-demo-no-key-needed
nova capture --output-dir "$DEMO/native" -- python "$REPO/examples/blackbox_demo/agent.py" --mode bad
kill $MOCK
export NATIVE=$(ls -d "$DEMO"/native/*)
nova validate "$NATIVE"
nova verify "$NATIVE"
```

`nova verify` reports the signature, log inclusion and per-file digests as OK, the signer as
self-asserted, no trusted time, and completeness as unknown: a seal does not show that every event of
the run was recorded.

## 3. A run for which you only have a trace

There is no `nova` command that ingests a trace file, so this step is Python. (`nova serve` also
accepts OTLP traces over HTTP; see the [user guide](../user-guide.md).)

```bash
cat > trace.json <<'JSON'
{"resourceSpans": [{
  "resource": {"attributes": [
    {"key": "service.name", "value": {"stringValue": "demo-agent"}}]},
  "scopeSpans": [{"spans": [{
  "traceId": "0af7651916cd43dd8448eb211c80319c", "spanId": "b7ad6b7169203331",
  "name": "chat synthetic-model",
  "startTimeUnixNano": "1767225600000000000", "endTimeUnixNano": "1767225601000000000",
  "status": {"code": 2},
  "attributes": [
    {"key": "gen_ai.operation.name", "value": {"stringValue": "chat"}},
    {"key": "gen_ai.provider.name", "value": {"stringValue": "openai"}},
    {"key": "gen_ai.request.model", "value": {"stringValue": "synthetic-model"}},
    {"key": "gen_ai.usage.input_tokens", "value": {"intValue": "80"}}]}]}]}]}
JSON
python - <<'PY'
import json
from pathlib import Path

from novafabric.otel.genai_ingest import ingest_otlp_json, write_ingest_capsule_finalized

result = ingest_otlp_json(json.loads(Path("trace.json").read_text()))
assert result.genai_spans, "no mappable spans"
capsule, finalized = write_ingest_capsule_finalized(result, Path("imported"))
assert finalized.sealed, "not sealed; run nova seal init first"
PY
export IMPORTED=$(ls -d "$DEMO"/imported/*)
nova validate "$IMPORTED"
nova verify "$IMPORTED"
```

The seal covers the capsule as imported. It does not show that the trace was accurate or complete
when it arrived, and spans the importer cannot map are not in it.

## 4. Replay

The mock model is stopped, so nothing can answer a model call except the capsule.

```bash
nova replay "$NATIVE" --mode forensic
nova replay "$NATIVE" --mode mocked
nova replay "$IMPORTED" --mode forensic
nova replay "$IMPORTED" --mode mocked; echo "imported mocked exit $?"
```

- `forensic` reads the capsule and runs nothing.
- `mocked` on the captured run **runs the agent again** and answers its model call from the capsule:
  `model calls: 1 of 1 served from the capsule`. It does not restore your environment variables: this
  agent stops before its call unless `OPENAI_BASE_URL` is still set, and the replay then reports
  `diverged`. The network line is what was observed, not a block, and calls on surfaces replay does
  not intercept run for real. Read [Replay](../user-guide.md) before replaying an agent that can
  change something.
- A `mocked` replay reports `fidelity: not_compared` here because some recorded file effects could not
  be compared. It is not a statement that the run would behave the same again.
- `mocked` on the imported capsule is refused with `CapsuleNotReplayable` and exit 1. The refusal is
  the correct answer: the spans hold no command and no responses.

## 5. Evidence Bundles

An Evidence Bundle needs its own Ed25519 key. It **contains a copy of the whole capsule**, and a
captured capsule holds prompts and responses by default (after secret redaction). Treat it as you
treat the capsule.

```bash
openssl genpkey -algorithm ed25519 -out signer.pem
openssl pkey -in signer.pem -pubout -out signer.pub.pem
nova export-evidence "$NATIVE" --key signer.pem --output native-evidence.zip
nova export-evidence "$IMPORTED" --key signer.pem --output imported-evidence.zip
nova verify native-evidence.zip --public-key signer.pub.pem
nova verify imported-evidence.zip --public-key signer.pub.pem
```

## 6. Hand over the incident

```bash
nova incident open --title "Agent advised disabling rate limiting" \
  --classification unsafe_recommendation --severity high \
  --occurred-at 2026-01-01T00:00:00+00:00 \
  --run-id "$(basename "$NATIVE")" --run-id "$(basename "$IMPORTED")" | tee incident.txt
export INCIDENT=$(sed -n 's/^Opened incident \([^ ]*\) .*/\1/p' incident.txt)
export NOVAFABRIC_EVIDENCE_TRUSTED_KEYS=$DEMO/signer.pub.pem
nova incident handover "$INCIDENT" --bundle native-evidence.zip \
  --bundle imported-evidence.zip --key signer.pem --output handover.json
nova verify-envelope handover.json --key signer.pub.pem
```

The handover signs which bundles belong to the incident. It states no cause unless you add one with
`--cause`, which is signed as your claim. An `approval=` or `decision=` link is your claim too, and is
reported as signed by no approver; `--approval` attaches an approval that was signed
([CLI reference](../cli-reference.md#nova-incident-handover-experimental)). If you leave a bundle
out, the command prints the run under `Linked runs with no bundle here` and signs that fact.
`signer.pub.pem` must reach the recipient by a route you both trust; a key sent along with the files
shows only that they agree with each other.

## 7. A changed record is refused

```bash
cp -r "$NATIVE" tampered
sed -i 's/disable_rate_limiting/reduce_max_connections/' tampered/model-calls.jsonl
nova verify tampered; echo "tampered verify exit $?"
```

`nova verify` exits 1 and names `model-calls.jsonl`. This protects a sealed capsule and a signed
bundle. It cannot show what was never recorded.

`$DEMO` holds throwaway keys; delete it when you are done.

## What this does not do

- No automatic trigger from an alert, and no link back to the tool that raised it (you can sign one as
  your own claim with `nova incident handover --link`).
- No root cause: one that you state with `--cause` is your claim, not a finding. No compliance conclusion.
- No replay of an imported trace.
- It was run with one model call and no tool calls; other replay surfaces are described in the
  [user guide](../user-guide.md).
