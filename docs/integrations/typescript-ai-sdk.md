# TypeScript agents: Vercel AI SDK

**Status: experimental.** An agent written with the [Vercel AI SDK](https://ai-sdk.dev) can send
its OpenTelemetry spans to `nova serve`, which writes them into a Run Capsule. This is an
**import of what the agent's telemetry reported**, not native capture: there is no Node
runtime, hook or replay for TypeScript in NovaFabric.

What was checked, with one synthetic agent against a scripted model on loopback (no provider,
key or real data):

| Component | Version |
|---|---|
| Node | 24.21.0 |
| `ai` | 7.1.18 |
| `@ai-sdk/openai-compatible` | 3.0.111 |
| `@ai-sdk/otel` (`OpenTelemetry` integration) | 1.0.209 |
| `@opentelemetry/api` | 1.9.1, the version `@ai-sdk/otel` depends on |
| `@opentelemetry/exporter-trace-otlp-http` (OTLP/JSON) | 0.223.3 (0.301 and later ask for `api` 1.10, which npm refuses here) |
| `@opentelemetry/sdk-trace-node` | 2.12.0 |
| `@novafabric/sdk` | 0.1.0, built from [`packages/nova-sdk-ts`](https://github.com/MSKazemi/novafabric/tree/main/packages/nova-sdk-ts); not on the npm registry as of 2026-12-23 |

That is the set the committed fixture was recorded with. The
[runnable example](#run-it-yourself) pins `ai` 7.1.20, `@ai-sdk/openai-compatible` 3.0.112 and
`@ai-sdk/otel` 1.0.211, and does not use `@novafabric/sdk`. Other versions, providers and
telemetry integrations are untested.

## Set it up

`otlpTraceEndpoint()` from the TypeScript client only returns the ingest URL and the
`Authorization` header. It captures and sends nothing; your OpenTelemetry exporter does. You
can also pass the URL and header yourself.

```ts
import { OpenTelemetry } from "@ai-sdk/otel";
import { NovaFabricClient } from "@novafabric/sdk";
import { OTLPTraceExporter } from "@opentelemetry/exporter-trace-otlp-http";
import { BatchSpanProcessor, NodeTracerProvider } from "@opentelemetry/sdk-trace-node";
import { generateText } from "ai";

const client = new NovaFabricClient({
  baseUrl: "http://127.0.0.1:4321/v0", // the helper drops /v0 and adds /api/otlp/v1/traces
  token: process.env.NOVA_INGEST_TOKEN!, // a token with the `operate` scope
});
const provider = new NodeTracerProvider({
  spanProcessors: [
    new BatchSpanProcessor(new OTLPTraceExporter(await client.otlpTraceEndpoint())),
  ],
});

await generateText({
  model, // your AI SDK model
  prompt: "…",
  telemetry: {
    integrations: new OpenTelemetry({ tracer: provider.getTracer("my-agent") }),
    recordInputs: false, // optional: do not send content at all
    recordOutputs: false,
  },
});
await provider.shutdown(); // flushes; without it a short script can lose the export
```

For tokens, sealing and what `nova serve` writes, see
[Seal an OTLP trace export as evidence](../user-guide.md#seal-an-otlp-trace-export-as-evidence-experimental).
Run `nova seal init` once, or the capsule is left unsealed. Then `nova verify <capsule>` works
offline.

## What the capsule holds

| In the agent | In the capsule | Status |
|---|---|---|
| Model call (`generateText`) | One model call each: model name, provider as the SDK names it, token counts, finish reason, times | Supported |
| Tool that ran | Tool name, call id, times, `success` | Supported |
| Tool that threw | Tool call `error`, run `partial` (`span_error`). The error message is withheld by default | Supported |
| Stream that broke off (`streamText`) | Model call `error`, run `partial`, no token counts | **The partial text the caller received is not exported**, so it is not in the capsule |
| Prompt, system text, answer, tool arguments and results | By default: shape and keyed digest, no values | Stored only at [`NOVA_CAPTURE_LEVEL=forensic` or `air_gapped`](../architecture/otlp-ingest.md) |
| `recordInputs: false`, `recordOutputs: false` | Names, ids, counts and times; the content never leaves the agent | Supported |
| `LegacyOpenTelemetry` (`ai.*` spans) | Model calls only | **Not supported: the tool call is missing**. The run is `partial` (`tool_call_not_recorded`) |
| `step N` and `invoke_agent` spans | No record of their own; `invoke_agent` gives the agent name | Expected |
| Process, command line, environment, files | Nothing: `env.lock` describes the importing machine | Not captured |
| Replay | — | Not supported and not tested for these capsules |
| Embeddings, reranking, `generateObject`, `ToolLoopAgent`, provider-run tools, other exporters | — | Untested |
| `nova api-proxy` as a second route for this client | — | Untested |

**What a sealed capsule proves here.** The bytes have not changed since ingest. It does not
prove that the spans were complete or true. Model names, token counts, tool outcomes, ids and
times are the exporter's **claims**, imported (`capture_mode: otel-import`,
`capture_level: ingested-otlp`). NovaFabric itself observed only the import: when it happened,
how many spans arrived, and the digests of what they carried.

## Compared with Python capture

`nova capture` runs a Python agent and records from inside its process. Here NovaFabric never sees
the agent, only the spans it chose to send:

| | Python, `nova capture` | TypeScript, this path |
|---|---|---|
| A call the telemetry did not report | Recorded when a capture hook covers it | Missing, and nothing shows it is missing |
| Command line, exit code, stdout and stderr | Recorded | Not captured |
| Environment (`env.lock`) | The agent's | **The importing machine's** |
| Files | File operations the capture recorder sees | Not captured |
| Network connections | HTTP requests to known model hosts only | Not captured |
| Order and time of events | Observed by NovaFabric | As the exporter states them |
| Replay | [Several modes](../user-guide.md#nova-replay) | Not supported |

`nova evidence completeness <capsule> --coverage` says the same for one capsule: `capture_mode` is
`otel-import` and `not_captured` lists these gaps (experimental).

## Run it yourself

[`examples/typescript-ai-sdk/`](https://github.com/MSKazemi/novafabric/tree/main/examples/typescript-ai-sdk)
installs a locked set of packages, runs a synthetic agent with telemetry off and on against a real
`nova serve`, and checks the capsules and an Evidence Bundle offline. It needs Node 22.6 or later
and exits 0 only when every step passed:

```bash
python examples/typescript-ai-sdk/run.py /tmp/typescript-ai-sdk
```

NovaFabric's own tests do not run Node: they run that script with recorded exports in place of the
agent. The script was run with real Node on 2026-12-24 (Node 22.24.0, npm 10.9.9, NovaFabric
commit `9ed729c35bb`), and all nine steps passed.

## Cost measured

The same two-request tool turn took a median of 3.78 ms with telemetry off and 5.70 ms with
telemetry on **and flushed after every turn**, over 40 pairs, on one machine with a loopback
model and collector. The collector replied at once, so ingest time is not included. Only the
medians were kept, not the single timings or their spread. This is not a benchmark. One turn
exported 4 to 10 KB. For ingest time and the 16 MiB body limit, see the
[user guide](../user-guide.md#seal-an-otlp-trace-export-as-evidence-experimental).

In the example's run with real Node, the agent process peaked at 121 MiB of memory with telemetry
off and 122 MiB with it on. That is one run of each, so the difference is not a measured cost. The
memory of `nova serve` was not measured.

## The fixture

The exported bytes are committed in
[`tests/fixtures/otlp/vercel-ai-sdk-7.1.18/`](https://github.com/MSKazemi/novafabric/tree/main/tests/fixtures/otlp/vercel-ai-sdk-7.1.18),
with the generator (`generate.mjs`, how to run it is at the top), a `ledger.json` counted
outside the telemetry, and a `MANIFEST.json` listing every npm package with its integrity hash.
The generator has no `package-lock.json`; the runnable example has one.
[`tests/otel/test_vercel_ai_sdk_interop.py`](https://github.com/MSKazemi/novafabric/blob/main/tests/otel/test_vercel_ai_sdk_interop.py)
ingests the files, checks them against the ledger, seals them, and verifies an intact and a
tampered Evidence Bundle without a network. It needs no Node.
