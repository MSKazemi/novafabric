# NovaFabric User Guide

This guide is the working reference for the shipped `nova` command surface:
what each command does, how to invoke it, and when to reach for it. It picks up
where the [getting started guide](getting-started.md) leaves off — that guide
walks you from install to your first capsule; this one is what you return to
once you are capturing, replaying, diffing, and auditing real runs.

## What you will learn

- How to **capture** any command as a portable, schema-valid, secret-scanned
  [Run Capsule](concepts.md) — with no changes to your application code.
- How to **inspect and validate** a capsule, and how to gate CI on capsule
  integrity and on the secret scanner's findings.
- How to **replay** a captured run (`mocked`, and the experimental `intervention`), how to
  run the checks that execute nothing (`forensic`, `semantic`, `exact`), and how to
  **diff** two runs structurally as a regression gate.
- How to query the **lineage graph** — provenance, blast-radius, replay-chain,
  time-travel — and emit OpenLineage events to a data catalog.
- How to use the **trust layer** — redaction and signed Evidence Bundles an
  auditor can verify offline (digests and signatures with stock tools, the full check with
  `nova verify`).
- How to capture **non-Python clients** through the transparent MCP and API
  proxies, and how to manage assets through the local **Asset Registry**.
- Which capabilities are **shipped and work today**, and which are **planned**
  design intent that you should not depend on yet.

NovaFabric is self-hosted: every command below runs entirely inside your own
infrastructure — laptop to cluster, online or air-gapped, with no accounts and
no telemetry. The five primitives it is built on — **Asset Registry**,
**Run Capsule**, **Replay**, **Lineage**, and **Evidence Bundle** — map
directly onto the workflow areas in this guide.

The guide is organized by workflow area, not alphabetically. Use the table of
contents to jump to what you need.

> **Both `nova` and `novafabric` refer to the same binary.** All examples use `nova`.

> **Maturity.** Nearly all commands documented here ship today but carry
> `experimental` maturity: they work, but on-disk formats and interface details
> may change before the v1.0 schema freeze. Anything labeled **planned** or
> **future design** is documented intent only and is **not** implemented — do
> not build on it. See [ROADMAP.md](../ROADMAP.md) for sequencing, and
> [What shipped experimental in v0.59](#what-shipped-experimental-in-v059) for
> the newest command groups.

---

## Table of contents

1. [Capture](#capture)
   - [nova capture](#nova-capture)
   - [SDK decorator (in-process capture)](#sdk-decorator-in-process-capture)
   - [Runners](#runners)
   - [Customizing the URL registry](#customizing-the-url-registry)
2. [Inspect and validate](#inspect-and-validate)
   - [nova validate](#nova-validate)
   - [nova scan-secrets](#nova-scan-secrets)
   - [Searching run content (experimental)](#searching-run-content-experimental)
3. [Replay and diff](#replay-and-diff)
   - [nova replay](#nova-replay)
   - [nova diff](#nova-diff)
4. [Lineage graph](#lineage-graph)
   - [nova lineage provenance](#nova-lineage-provenance)
   - [nova lineage blast-radius](#nova-lineage-blast-radius)
   - [nova lineage replay-chain](#nova-lineage-replay-chain)
   - [nova lineage time-travel](#nova-lineage-time-travel)
   - [nova lineage import](#nova-lineage-import)
   - [nova lineage emit-openlineage](#nova-lineage-emit-openlineage)
5. [Trust layer](#trust-layer)
   - [nova redact](#nova-redact)
   - [nova export-evidence](#nova-export-evidence)
   - [Cryptographic sealing (experimental)](#cryptographic-sealing-experimental)
6. [Non-Python client capture](#non-python-client-capture)
   - [nova mcp-proxy (experimental)](#nova-mcp-proxy-experimental)
   - [nova api-proxy (experimental)](#nova-api-proxy-experimental)
7. [Asset registry](#asset-registry)
   - [nova register](#nova-register)
   - [nova suggest-register](#nova-suggest-register)
   - [nova list](#nova-list)
   - [nova inspect](#nova-inspect)
   - [nova promote](#nova-promote)
   - [nova rollback](#nova-rollback)
   - [nova capture — asset status gate](#nova-capture--asset-status-gate)
   - [nova eval](#nova-eval)
   - [nova report](#nova-report)
8. [Local dashboard](#local-dashboard)
   - [nova serve (experimental)](#nova-serve-experimental)
9. [Environment variables](#environment-variables)
10. [What shipped experimental in v0.59](#what-shipped-experimental-in-v059)
11. [What shipped in v0.75–v0.94](#what-shipped-in-v075v094)
12. [Summary and next steps](#summary-and-next-steps)

---

## Capture

Capture is the entry point to everything else. It turns a command — a script, an
agent, an HPC training run, a notebook cell — into a **Run Capsule**: a
directory identified by a time-sortable ULID that holds what NovaFabric recorded
about one execution. A capsule is the unit you later replay, diff, trace, and export.

### nova capture

The core capture command. Wraps any command and records its execution as a
replayable Run Capsule. No changes to your code are required.

```bash
nova capture python train.py --lr 0.001
nova capture python my_agent.py
nova capture -- python -c "import sys; sys.exit(1)"
```

Capsules are written to `$NOVAFABRIC_HOME/capsules/<ulid>/` by default
(`~/.novafabric/capsules/<ulid>/` when `NOVAFABRIC_HOME` is unset;
`$NOVAFABRIC_CAPSULE_DIR` overrides the base). Use `--output-dir` to change the
base directory for one run:

```bash
nova capture --output-dir /mnt/experiment-runs python train.py
```

Use `--` to separate `nova capture` flags from commands that contain their
own flags:

```bash
nova capture -- python script.py -v --config cfg.yaml
```

NovaFabric's exit code mirrors the wrapped command's exit code. A command that
exits 1 will cause `nova capture` to exit 1 — but **the capsule is still written
on failure**, with `status: failure`, an `error` block, and the full artifacts
(a command killed by a signal is recorded with `status: aborted`).
Capture never silently drops a run: success and failure are both evidence.

On success:

```
✓ Capsule written: /home/me/.novafabric/capsules/01HXAY7M5JZ8R7K4P9DPBYK2WX  (run_id=01HXAY7M5JZ8R7K4P9DPBYK2WX)
```

A line that starts with `replay:` follows. It says whether a strict mocked replay could serve
what was recorded.

When the command fails, a second line says where its output is:

```
✗ Capsule written: /home/me/.novafabric/capsules/01HXAY7M5JZ8R7K4P9DPBYK2WX  (run_id=01HXAY7M5JZ8R7K4P9DPBYK2WX)
  The command exited with status 1. Its output is in /home/me/.novafabric/capsules/01HXAY7M5JZ8R7K4P9DPBYK2WX/outputs/stderr.txt
```

**What gets captured.** The following transports are hooked automatically via a
`sitecustomize.py` injected over `PYTHONPATH` — no SDK decorator, no import in
your code. If the library is not installed, its hook is silently skipped, and a
capsule is still written even when no AI SDK is present at all:

| Transport | What is recorded |
|---|---|
| `openai` SDK | `chat.completions.create` calls → `model-calls.jsonl`; since v0.105.0 also `responses.create`, async and streamed calls |
| `anthropic` SDK | `messages.create` calls → `model-calls.jsonl`; since v0.105.0 also async and streamed calls |
| `httpx` | Requests to URL-registry-classified hosts → `model-calls.jsonl` and `network_events.jsonl` |
| `httpx2` | Same as `httpx`, for the client `openai` 3.x uses by default; patched only when `httpx2` is installed (works today) |
| `requests` | Same classification as `httpx`; covers LangChain, LlamaIndex, `boto3` |
| `aiohttp` | Async wire-level capture; covers async LangChain, FastAPI agents |
| `urllib3` | Lowest-tier wire-level capture; covers `boto3`/Bedrock |
| `mcp` SDK | `ClientSession.call_tool` invocations → `tool-calls.jsonl` |
| Plugins | Any class in the `novafabric.hooks` entry-point group (experimental) |

The `requests` and `urllib3` hooks use a shared layering guard so a single
`requests.post()` produces exactly one record even though `requests` calls
`urllib3` internally.

**Streaming timing (works today).** A streamed call captured through one of the
paths in the table below records `nova.streaming.first_token_ms`; streamed calls
captured any other way carry no `nova.streaming` timing. Despite its name, the
value is **not** a measurement of time to first token. It is a client-side timing
whose start and stop points depend on how the call was captured:

| Capture path | Timer starts | Timer stops when your code reads |
|---|---|---|
| `openai` and `anthropic` SDK hooks (sync and async), including the `messages.stream()` helper | when the SDK has returned the stream object (for `messages.stream()`: when the `with` block has been entered and the stream is open) | the first stream item of any kind, including metadata-only ones (`response.created`, `message_start`, a role-only chat chunk) and tool-call-only ones |
| Ollama over `httpx` / `httpx2` | when the response headers have arrived | the first complete NDJSON object |
| Bedrock `converse-stream` over `urllib3` | when the HTTP request starts | the first non-empty body bytes |

- On the SDK and Ollama paths the value leaves out everything before the start
  point: connecting, sending the request, waiting for the response headers and,
  for the SDKs, their retries.
- On every path it includes any time your code spends before it reads. It is not
  when the data reached your machine, not server-side time to first token, and
  not the time to the first visible text.
- `null` means it was not timed, for example because nothing was delivered. A stream that is
  closed or breaks after its first item keeps its value.
- `duration_ms` on the same record starts when the request does, so do not
  subtract one from the other. Do not compare the value across capture paths.

**OTel GenAI semantic conventions.** Every model-call record follows the
[OpenTelemetry GenAI semantic conventions](https://opentelemetry.io/docs/specs/semconv/gen-ai/).
All "Required when applicable" fields are extracted: `temperature`, `top_p`,
`top_k`, `max_tokens`, `stop_sequences`, `seed`, `frequency_penalty`,
`presence_penalty`, `response.id`, and `finish_reasons`. The `temperature`,
`top_p`, and `seed` fields are what make a later `exact` replay eligibility
check possible (see [nova replay](#nova-replay)).

**Export the run as portable OTel spans (experimental, NF-032/033).** Because those
semconv attributes are already stored, `--emit-otel-genai` maps the finished capsule
*outward* to OTel GenAI `gen_ai.*` spans (a root `invoke_agent` span, a `chat` client
span per model call, an `execute_tool` span per tool call) written to
`<capsule>/otel-genai-spans.json`. The file is written before the capsule is finalized,
so it is secret-scanned and, when the capsule is sealed, covered by the seal
(`nova verify` fails if it is edited). Message content is **off by default** (ADR-0021); add
`--capture-content` to include request messages, routed through the same secret-redaction
gate as capture and size-bounded. A model/tool call that recorded a `log_level`
(ADR-0127) also carries its OTel `SeverityNumber` projection as
`novafabric.severity_number` / `novafabric.severity_text` (`debug`→5, `info`→9, `warn`→13,
`error`→17; **experimental**); a call without a level gets neither attribute — no severity is
fabricated. The call streams are read without following a link: a `model-calls.jsonl` or
`tool-calls.jsonl` that is a link, FIFO or device gives no spans (and a logged
`capsule_file_not_followed` warning), and a line that is not a JSON object is skipped. The OTLP
ingest endpoint (`POST /api/otlp/v1/traces`) reads the pair back
(**experimental**, ADR-0127 P4 inbound): an exported span re-imported into a capsule keeps
its `log_level` (recorded with `log_level_source: adapter`; an `ERROR` span status still
wins when more severe). A span event's OTel `SeverityNumber` is consumed the same way
(TRACE collapses to `debug`, FATAL to `error`); malformed values are ignored, never guessed.
Emit with:

```bash
nova capture --emit-otel-genai python my_agent.py
```

### Seal an OTLP trace export as evidence (experimental)

An OTLP/JSON trace export (`resourceSpans`) can be turned into a Run Capsule, sealed and
verified offline. Send it to `POST /api/otlp/v1/traces` on `nova serve`, or ingest a file
from Python (there is no `nova` ingest command). Run `nova seal init` once first; without a
signing profile the capsule is written **unsealed**.

```python
import json
from pathlib import Path

from novafabric.otel.genai_ingest import (
    dropped_keys_listed,
    ingest_otlp_json,
    read_otlp_export,
    write_ingest_capsule_finalized,
)

result = ingest_otlp_json(json.loads(read_otlp_export(Path("export.json"))))
assert result.genai_spans, "no mappable spans: nothing worth sealing"
capsule, finalized = write_ingest_capsule_finalized(result, Path("capsules"))
print(capsule, "sealed:", finalized.sealed)
print("values not stored for:", dropped_keys_listed([result]))
```

```bash
nova verify capsules/<run_id>
```

**Size limit (experimental).** `read_otlp_export` reads a file, or a pipe, no further than
16 MiB, the body limit of the HTTP route, and raises `OTLPIngestError` beyond it before
anything is parsed. `ingest_otlp_protobuf` and `ingest_otlp_protobuf_by_trace` refuse larger
bytes before they decode them; read a protobuf file with `read_otlp_export` too. For a larger
export that you trust, pass `max_bytes=` to the function. It is a function argument only:
there is no setting for it, and the route's limit does not change. `ingest_otlp_json` takes a
value that is already parsed, so it cannot bound what reading it cost.

**Span limit (experimental).** One export holds at most 100,000 spans (`MAX_SPANS`), which is
far above one batch of an exporter (an OTel collector sends 8,192 by default). The route answers
400 and the Python functions raise `OTLPIngestError`; nothing is written. Split the export, or in
Python pass `max_spans=` for one that you trust. No setting changes the route's limit.

**Element limit (experimental).** One export also holds at most 1,000,000 list items
(`MAX_ELEMENTS`): resource and scope blocks, spans, attributes, events, links and the values of
an array. An empty one is two bytes on the wire and far larger once parsed. 16 MiB of attributes
that carry names and values holds fewer. The answer and the error are those of the span limit;
in Python pass `max_elements=` for an export that you trust.

**Object and array limit (experimental).** Both OTLP routes refuse a JSON body of more than
1,250,000 objects and arrays (`MAX_JSON_CONTAINERS`), counted in the text before it is parsed:
`{}` is two bytes there and many times that in memory. A protobuf logs export is held to the
1,000,000 list items above, counted before it is decoded. 16 MiB of items with a value holds
fewer. No setting changes these limits.

**Attributes that are left out (experimental).** A span attribute outside `gen_ai.*` and
`novafabric.*` that the mapping does not read is not stored. `metadata.otlp.attributes_dropped`
and `attributes_dropped` in the response count them, once for each span that had one.
`metadata.otlp.dropped_attribute_keys` and `dropped_attribute_keys` name the keys: the
sender's text, searched for secrets and cut like names, at most 32 entries, the last of which
then says how many more there are. The response's `unmapped_attribute_keys` and
`content_fields_withheld` are lists of the sender's keys too and follow the same rules.
In a key name, in these lists and in the records (experimental), an e-mail address is written
as `[REDACTED:email]`, together with any dotted words joined to it, a UUID as
`[REDACTED:uuid]`, and a run of 16 or more hex digits that holds both a digit and a letter as
`[REDACTED:hex]` (a trace id or a commit hash in a key name too; where the secret search, which
goes first, takes it for a key, it has that rule's mark); two keys that then read the
same are told apart by a `#<number>` suffix. The search for other secrets is by pattern: a
token of no known form used as a key name is listed as sent, for example one of 16, 24 or 48
mixed letters and digits that is not hex, which reads like a camel-case name. In Python,
`result.dropped_keys`, `result.unmapped_keys` and `result.withheld_keys` hold every key as
sent, except one with such an identifier: it is searched for secrets first, then masked (one
that is past the search limits is `[withheld: N characters]`); `attribute_keys_listed` gives any of them as the response
does. A key that was read under a `gen_ai.*` name, as OpenInference
keys are, is listed too. The count does not cover the attributes of spans counted as skipped,
of resources and scopes, or the known `gen_ai.*` keys on a tool or agent span that its record
has no field for.

**What is kept of message content (works today).** By default, OTLP ingest keeps span
structure and keyed digests and withholds message content. Message and choice arrays, system
instructions, tool arguments and results, the span status message, and any other
`gen_ai.*`/`novafabric.*` value that is not a number, a boolean or a short structural label
(such as `gen_ai.provider.name`) are not stored. Each record lists them under
`otlp.content_withheld` with their shape (type, item count, roles, finish reasons, part types,
tool-call ids and names, and character counts) and a `digest` block:
`{"alg": "hmac-sha256", "key_id": "<16 hex>", "digest": "<64 hex>"}`. The digest is an
HMAC-SHA-256 of the value under a per-installation key at
`$NOVAFABRIC_HOME/content-digest.key` (created `0600` on first use), with the field name mixed
in, so equal values in one field give equal digests on one installation. The hex is uppercase
because the secret scan treats a bare lowercase 64-character hex string as a credential and
would mask it. Of tool arguments and results (`gen_ai.tool.call.arguments`, `.result`) only the
type, item count, character count and digest are kept, with `encoding: json` for JSON sent as
text: a `role` or a tool-call name in them is data, not a label, and a number or a boolean is
withheld too. The same holds for each member of a payload a sender flattens into dotted keys
under one of those two names, and (works today, not in v0.129.0 or earlier) for
`gen_ai.tool.arguments`, `gen_ai.tool.result` and the arguments or result of a flattened tool call,
function call or message part, such as `gen_ai.completion.0.tool_calls.0.arguments` or
`gen_ai.input.messages.0.parts.0.response`, with their members; the key names themselves are
recorded. A number or a boolean under any other member of a flattened message, instruction or tool
definition (`gen_ai.prompt.0.content`, `gen_ai.system_instructions.0.content`) is withheld too. **Digests are per
installation:** two digests can be compared only when their
`key_id` is the same, and a digest is not a plain SHA-256 of the text. If the key cannot be
read or created, ingest still succeeds and still withholds the content; each `digest` is then
`null` with a `reason`, and the manifest records `otlp.content_digest_unavailable`.

The manifest records `metadata.otlp.content: digest` and the key's
`metadata.otlp.content_key_id`; the HTTP response says `"content": "digest"` and lists the
fields in `content_fields_withheld` (`result.withheld_keys` in Python). To store the content,
set `NOVA_CAPTURE_LEVEL=forensic` (or `air_gapped`) in the environment of `nova serve` and
restart it; the manifest then says `otlp.content: full`, and each record also lists the same
digests under `otlp.content_digests`. A request cannot change this. In Python, the level is read
when `ingest_otlp_json` is called, or pass `content="full"` or `content="digest"` (and
optionally `digest_key=` with 32 bytes). Span, tool and agent names are kept in both modes, cut
to 256 characters; one over 4,096 characters is replaced by `[withheld: N characters]`. So is
each further name once a request's names of over 256 characters, with the names of the producers,
schema URLs and left-out attribute keys it lists, reach 131,072 characters; a repeated name counts once. `metadata.otlp.names_withheld` and
`names_withheld` in the response say how many. Capsules
ingested before this default are not changed.

`nova diff` compares withheld content by digest only when both sides use the same `key_id`;
otherwise it reports the call's content as **not comparable**, never as unchanged, and
`--assert-no-regressions` exits 2.

**A digest is an equality oracle.** It keeps a withheld value from being read, not from being
confirmed: anyone who can ingest under the same installation key (the `operate` scope) and
read capsules can confirm a guess of the original text, by ingesting a span that carries the
guessed text in the same field and comparing the two digests. Short or predictable values are
the easiest to confirm. This is accepted for this design. Digests are per installation and
cannot be compared across installations.

**When ingest stores content, it is recorded (works today).** When `nova serve` starts with
`NOVA_CAPTURE_LEVEL=forensic` or `air_gapped`, it logs one WARNING that names the level, says
that OTLP trace ingest will store message content, and says how to stop it: unset
`NOVA_CAPTURE_LEVEL` (or set it to `standard`) and restart `nova serve`. Each ingest at those
levels that writes a capsule appends one `otlp.ingest.content_stored` record to the dashboard
audit log (`$NOVAFABRIC_HOME/dashboard-audit.jsonl`). Its `args` hold `capsule_id`,
`capture_level`, `content_fields_stored` (how many content values were stored),
`model_call_count` and `tool_call_count`; `result` is `ok`, or `error` when finalization failed
and left the capsule unsealed, or when the capsule write failed. The record never holds a
content value or a digest. An ingest at the default level, a refused request and a payload with
no GenAI span append no record.

**Upgrading: capsules ingested before this default.** Capsules ingested earlier are not
modified: nothing is rewritten, re-sealed or deleted, so they may still hold message content.
They have `capture_mode: otel-import` and no `metadata.otlp.content` key; a capsule written
from the result of `ingest_otlp_json` or `ingest_otlp_protobuf` since then always records it
(`digest`, or `full` at `forensic`/`air_gapped`). This read-only listing prints the manifest of
each capsule without the key and changes nothing (run it in the directory `nova serve` writes
to, or the one you passed as `--capsule-dir`):

```bash
cd "${NOVAFABRIC_CAPSULE_DIR:-${NOVAFABRIC_HOME:-$HOME/.novafabric}/capsules}"
grep -l -x 'capture_mode: otel-import' -- */capsule.yaml | xargs -r grep -L -F 'otlp.content:' --
```

A capsule written from a hand-built `GenAIIngestResult` also lacks the key and is listed too.
What to keep is a retention decision; NovaFabric deletes nothing on upgrade.

**What a passing verification means.** The capsule's files have not changed since they were
sealed at ingest. It does **not** mean the trace is true or complete: NovaFabric did not
observe the run, and an exporter can omit, sample or invent spans before ingest. Without
`--ca-bundle` the signer is `SELF-ASSERTED`, so anyone holding the capsule could alter it and
re-seal it with another key; pin the signer you expect. Without an anchored RFC 3161
timestamp the ingest time is only the importing machine's clock.

**Imported model and tool records are partial.** The source span does not give every field a
captured record has, and ingest does not invent one. A model record can lack its times,
provider, request or response model, token counts, and its messages and choices (withheld by default).
A tool record lacks `transport` and `mutates`, and can lack its times. It has `arguments` and `result`
only at `forensic`/`air_gapped`, and only when the span reports them as objects. An operation name such
as `general` or `self_check_input` from NeMo Guardrails is kept as sent. This holds for every trace sent
this way, from MLflow, Langfuse, NeMo Guardrails or another producer. The record schemas
([`model-call.schema.json`](../src/novafabric/schemas/model-call.schema.json),
[`tool-call.schema.json`](../src/novafabric/schemas/tool-call.schema.json)) accept such records
(experimental); those of earlier releases reject them. Read an absent field as unknown.

**Which attributes are mapped.**

| Capsule field | OTel GenAI | OpenInference |
|---|---|---|
| model | `gen_ai.request.model`, `gen_ai.response.model` | `llm.model_name` |
| provider | `gen_ai.system`, else `gen_ai.provider.name` (the current OTel name, also kept under `otlp.unmapped`) | `llm.provider`, `llm.system` |
| token usage | `gen_ai.usage.input_tokens`, `.output_tokens`, else the older `.prompt_tokens`, `.completion_tokens` (also kept under `otlp.unmapped`) | `llm.token_count.prompt`, `.completion` |
| token total, in `nova.usage` only | `gen_ai.usage.total_tokens`, else `llm.usage.total_tokens` | not mapped |
| request parameters | `gen_ai.request.*` (temperature, top_p, top_k, max_tokens, seed, penalties, stop_sequences, choice.count) | `llm.invocation_parameters` (JSON; no choice count) |
| response id, finish reasons | `gen_ai.response.id`, `.finish_reasons` | not mapped |
| content (stored only at `forensic`/`air_gapped`; otherwise its shape and keyed digest under `otlp.content_withheld`) | `gen_ai.input.messages`, `.output.messages`, `.request.messages`, `.response.choices`, `.system_instructions` | `input.value`, `output.value`, `llm.input_messages`, `llm.output_messages`, `llm.prompts` |
| tool | `gen_ai.tool.name`, `.call.id`, `.description`, `.type` | `tool.name`, `tool.description`, `tool_call.id` |
| agent name | `gen_ai.agent.name` | `graph.node.name` |
| Langfuse prompt name and version (on a model call, under `otlp.unmapped`; see [the Langfuse guide](integrations/langfuse.md#which-langfuse-prompt-a-run-used)) | `langfuse.observation.prompt.name`, `.version`, or `langfuse.prompt.name`, `.version` | same keys |

The older token names are those of the GenAI conventions before 1.27.0. OpenLLMetry's OpenAI
instrumentation sent them up to 0.47.5, and the Vercel AI SDK in 3.3.0; this comes from their
source, no export of either was tried. If a span carries both names, the current one is the count,
even when they differ, and the other value stays under `otlp.unmapped`. A total is stored as sent
and is not checked against the other two.

A `generation`, `embedding` or `tool` span of the Langfuse SDK, which has only `langfuse.*`
attributes, is imported too *(experimental)*; see
[what is taken from it](integrations/langfuse.md#which-langfuse-prompt-a-run-used).

An OpenInference `CHAIN` span is an agent span: it names the agent if it is the first one, and
records no call.

**NeMo Agent Toolkit** *(experimental; recorded from `nvidia-nat-opentelemetry` 1.10.0)*. The
toolkit exports functions, workflows and tasks all as `CHAIN`, so ingest also reads its
`nat.span.kind`:

- A `FUNCTION` span is a tool call named by `nat.function.name`. Its arguments and result are
  not recorded.
- The `WORKFLOW` span names the agent, from `nat.subspan.name`. The span of the workflow's own
  entry function (`<workflow>`) is not a tool call and does not name the agent.
- Where a framework plugin also reports the call as a `TOOL` span with the function span
  directly under it, one tool call is recorded. A function span that failed under a `TOOL`
  span that reads as a success is recorded as well. This shape follows the plugin's source
  (`nvidia-nat-langchain` 1.10.0); no export of it was recorded.
- `TASK` and `CUSTOM` spans stay agent spans. A deployment that renames the `nat.` prefix
  (`NAT_SPAN_PREFIX`) is not recognised.

**NeMo Relay** *(experimental; recorded from `nemo-relay` 0.11.3 and 1.0.1, OpenTelemetry file
sink)*. **Export the `openinference` projection** if refusals matter: it is the only one of the
three whose guardrail spans ingest can read. A refusal there becomes a `blocked` record named
after the guardrail, with the refused tool in `details.target_name`. A target that is not
shaped like a name (up to 256 letters, digits and `_.:/@+-`), that matches a secret rule, or that has over 4,096
characters, is left out and the record says `details.target_name_withheld: true`. What an import does not
show, and why:

- **A tool that started and never ended** was in none of the three projections. Nothing else in
  the export names it unless a model asked for it, so the run is not marked for it. Relay's
  ATOF file has its start event, but ATOF is not an OTLP export and is refused.
- **A refused call** gets no tool call record: Relay exports no tool span and no call id for
  it. Where a model asked for the call, the run also says `tool_outcome_missing`.
- **Marks** (`approval.denied` and Relay's own rejection mark) are span events, which are not
  read. An application chooses a mark's name and data, so neither is a verdict.
- **The `gen_ai` projection** says nothing about a guardrail span beyond its name, so a refusal
  is not seen. A refused call that no model asked for then reads `success`.
- **The `full` projection** has only `nemo_relay.*` attributes: nothing is imported and no
  capsule is written.
- **The producer's version** is not in the export.
- **The rejection reason** is free text and is not copied.

**NeMo Guardrails** *(experimental; recorded from `nemoguardrails` 0.25.0)*. A rail span
(`guardrails.rail`) that blocked is recorded with its `rail.name`, `rail.type` and outcome, and
the run is `partial`; the table below has the reason codes. The model call a self-check rail made
stays `success`, because the call itself worked. Not recorded: rails that let the request through
and action spans (only counted), a rail's decisions, reason and input, and span event content.
`rail.stop` false says only that the rail did not stop the request, not that it passed it, so no
`passed` record is made; an action span reports a step inside a rail, not a verdict. With
`enable_content_capture`, Guardrails puts prompts, answers and user messages on span events.
They are not imported at any capture level, and no digest of them is kept: each is one rendered
string, not the role-tagged messages a model call record holds. Keep the export if you need them.
A refusal that no rail marks with `rail.stop`, such as a dialog flow that only answers with a
refusal, is not noticed.

**OpenInference `GUARDRAIL` spans** *(experimental)*. The conventions define no attribute for the
verdict, and a span status of `OK` is not one. So a `GUARDRAIL` span leaves the run alone only
when its producer reports a pass in one of these two ways:

- NeMo Agent Toolkit 1.10.0: `status` is `ok` in `nat.metadata`. It is `blocked` when the
  guardrails middleware stopped the step, and the exception's class name when the rail raised.
- NeMo Relay 0.11.3 and 1.0.1: `nemo_relay.end.output.allowed` is `true` and `.rejected` is
  `false`.

Any other `GUARDRAIL` span is recorded and the run is `partial`. The outcome is `blocked` only
when the producer reports a block, and `error` otherwise. Where nothing reports that the check
failed either, the record's `details` carries `"reason": "no_verdict_reported"`: the check may
well have passed.
**That includes every check from a producer that reports no verdict**, even one that passed: the
OpenAI Agents and Guardrails AI OpenInference instrumentations are two, so their runs read
`partial` with `guardrail_outcome_unknown`. Only the span name, the outcome and, from NeMo Relay,
the checked target's name are recorded.

**Not kept — keep the original export if you need any of this.**

- The export file itself is neither stored nor hashed, so the capsule cannot show which
  file it came from.
- Trace ids (except that of an MLflow trace, below), span ids, parent links, resource and scope
  attributes.
- OpenInference's flattened messages (`llm.input_messages.0.message.content` and the like).
- Values of other attributes outside `gen_ai.*`/`novafabric.*`, except the Langfuse prompt
  name and version of a model span, the Airflow task identity and the MLflow trace (both below).
  Their keys appear in
  `result.dropped_keys` in Python (which also lists some keys whose values were mapped,
  such as `llm.model_name`); the HTTP response and the capsule do not list them.
- Some `gen_ai.*`/`novafabric.*` attributes, with no entry in any list: on tool spans the
  provider, model, response id, operation name and agent name; on model spans
  `novafabric.content.truncated`, `novafabric.semconv_maturity` and `gen_ai.tool.call.id`.
  So the capsule does not show that an exporter had truncated the content. Message
  attributes on a tool or agent span are not stored in either mode; their keys are listed
  in `result.dropped_keys`.
- Which span is missing or repeated: span ids are not stored. A span sent twice in one
  request, unchanged and under the same resource and scope, is one call, and only the number of copies left out is kept. In two
  different requests it is a call in the capsule of each. A span the exporter left out is
  noticed only if something else in the export points at it (see the table below).
  Compare against the exporter's own count if that matters.
- Any check of record schemas: `nova validate` does not check call records (see "The
  record schemas" below). Calls stay in the order sent.
- Span events, except for their severity and an agentic run's approval (below).
  `metadata.otlp.span_events_not_kept` says how many others
  the spans had, marks and exception events among them. A mark is not read as a verdict, so an
  action that only a mark reports as refused does not change the run's status.
- Workflow spans (`invoke_workflow`, and any other `invoke_…` operation than `invoke_agent`). Such a
  span wraps calls that have spans of their own, so it is never a model call, and token counts on
  it are not added to theirs. It is counted in `metadata.otlp.spans_skipped`. The capsule does not
  say that one of the skipped spans was a workflow: its name, times and usage are not kept, and only
  `result.dropped_keys` in Python lists its attribute keys. If it failed, the run still says
  `span_error`. Two exceptions: with a `gen_ai.agent.*` attribute it is read as an agent span, which
  names the agent, and an export with nothing but workflow spans makes no capsule.
- Spans with nothing mappable (only counted), and agent or chain spans beyond the first
  one's name.

**Mastra** (checked with `@mastra/otel-exporter` 1.6.5, `@mastra/core` 1.89.0): point the
exporter's custom provider at the endpoint, JSON or protobuf. Model and tool calls are
mapped. Workflow, step, suspend and resume spans are only counted, a failed attempt that was
retried was not in the export at all. Prompts, answers and tool payloads are described, not
stored, unless the server runs at `NOVA_CAPTURE_LEVEL=forensic` or `air_gapped`; with that level,
pass `tracingOptions: { hideInput: true, hideOutput: true }` to the run to keep them out.

**Who says so.** NovaFabric does not observe an imported run, so **no field about the run is
NovaFabric-observed**. A value in the capsule is either *vendor-attested* (copied from the
export), derived from those copies, or NovaFabric's own record of the import. The last group
says something about the importing step, not about the agent.

**Copied from the export** (vendor-attested: whatever the exporting system claimed; sealing does not check it):

- every `gen_ai.*` value in `model-calls.jsonl` and `tool-calls.jsonl`, including the
  OpenInference values renamed as above, and unknown ones under `otlp.unmapped` (by
  default only the values that are kept, see "What is kept of message content")
- `started_at` and `finished_at` of each call, the manifest's `created_at` and
  `finished_at`, error status messages (at `forensic`/`air_gapped` only), severity levels,
  and `metadata.otlp.agent_name`
- the Airflow task identity of a model or tool span (experimental), in the call's
  `extensions["io.novafabric.airflow"]`: `dag_id`, `dag_run_id`, `task_id`, `map_index` and
  `try_number`, the names an Airflow correlation receipt uses. They come from the `airflow.*`
  attributes that Airflow's common.ai provider 1.3.0 documents, and are kept in clear text after a
  search for secrets. A value that is empty, too long or of another type is dropped, and so are the
  task instance's own id and the identity on an agent span. Tested with spans made by hand, not with
  an export from Airflow
- the MLflow trace of a model or tool span that MLflow sent (experimental), in the call's
  `extensions["io.novafabric.mlflow"]`: `trace_id`, and `experiment_id` if a span of that trace states
  one. An id of another form is dropped, not cut. See
  [which trace a capsule came from](integrations/mlflow.md#which-trace-a-capsule-came-from)
- the agentic run a span states (experimental): `agenticrun.uid`, `name`, `namespace` and `phase`,
  in the call's `extensions["io.novafabric.agentic_run"]`, and the uids in
  `metadata.otlp.agentic_run_uids`. An `agenticrun.approval.completed` span event that says
  `Approved` or `Denied`, on a span with no `gen_ai.*` attribute, becomes a record in `human_approvals.jsonl`, with the approver the sender
  named (`not-stated` without one) and `stated_by: otlp-sender`. NovaFabric did not see anyone
  approve, so this record is no evidence of human oversight: the Annex IV export, the CAT audit trail
  and the completeness counts show it apart and count it in nothing.
  The option's title and the serialised approval object are
  not kept. Tested with simulated spans, not with an export from a running system

**Derived by NovaFabric from the export** (only as good as the input): `duration_ms`, each
call's and the run's `status` (see the table below), `metadata.otlp.status_reasons`,
`gen_ai.operation.name` when
inferred from an OpenInference span kind (retriever and reranker spans become `embeddings`)
or defaulted to `chat`, `tool_name` when taken from the span name or `unknown`, a
`gen_ai.response.finish_reasons` spelling rewritten to the schema's value (`tool_call` to
`tool_calls`; what was sent is kept in `extensions["io.novafabric.provider_finish_reasons"]`),
call counts and `lineage.jsonl`.

**Filled in by the importer** on each call record: `schema_version`, `semconv_version` (of
the attribute names the record uses, not the exporter's), `parent_span_id` (the capsule's
ingest span, or one that groups calls as in the table below; never the exported parent), and on tool calls `tool_version`, `tool_provider` and
`mutation_class` as `unknown`, with `agent_call_id`, `arguments_schema_ref` and
`result_schema_ref` null.

**Messages in the record's own fields** (experimental). At `forensic`/`air_gapped`, a model
call that reports `gen_ai.input.messages` or `.output.messages` also gets
`gen_ai.request.messages` (with `gen_ai.system_instructions` as its first, `system`
message) or `gen_ai.response.choices`. The attributes stay as sent. A field is made only if
every message in it converts in full: text parts, assistant `tool_call` parts whose
arguments are a JSON object, and one `tool_call_response` per `tool` message (a result that
is not text is written as its JSON text). Anything else, such as a media or reasoning part,
an unknown key, plain text instead of a message list, or an unknown finish reason, leaves
the field absent. A choice with no reported finish reason says `null`. The JSON strings of
one export may parse into at most as many values as its element limit (1,000,000, counted
by brackets and commas); messages past that stay only in the attributes. The default level
makes neither field. Neither field is added when the record line
would then pass 15 MiB, because some readers skip lines over 16 MiB; the attributes stay.

A source may also send `gen_ai.request.messages` or `gen_ai.response.choices` itself. At
`forensic`/`air_gapped` the record holds it under that name only when `model-call.schema.json`
accepts it. Otherwise the value stays as sent under `otlp.unmapped`, and a JSON text of a list
the schema accepts is also written as the field. So plain text, or a list in another shape, no
longer fills the field (experimental).

**Tool arguments and result in the record's own fields** (experimental). At
`forensic`/`air_gapped`, a tool call that reports `gen_ai.tool.call.arguments` or `.result`
also gets `arguments` or `result` when the value is an object, or the JSON text of one. Plain
text, a list or a number is not wrapped into an object and stays only in the attribute. The
element limit and the 15 MiB line limit above apply here too.

**The record schemas.** A field the span does not report is left out, never filled with a
guess. An imported tool record always lacks `transport` and `mutates`, and lacks `arguments`
and `result` unless made as described above. `tool-call.schema.json` makes these optional,
and also `started_at`, `finished_at` and `duration_ms` (experimental): absent means not
reported, which is unknown, never false, empty or zero. Releases before this change reject
such a record. A model record lacks `gen_ai.request.messages` and `gen_ai.response.choices`
in the default content mode, and in `full` mode when the messages do not convert as described
above. `model-call.schema.json` makes these two optional on an imported record, one that
carries a non-empty `novafabric.mapping_version`, and also `started_at`, `finished_at`,
`duration_ms`, `gen_ai.system`, `gen_ai.request.model` and `gen_ai.response.model`
(experimental). Every other record still needs them. The mark says which mapping wrote the
record; it is not proof that the record was imported, because anyone who can write the file
can add it. Releases before this change reject such a record. On such a record
`gen_ai.operation.name` may also be any non-empty name (`general`, say): it is kept as sent. A
captured record still has one of the listed names. A token count
the span does not report is left out too, and the record is valid without it as long as
`nova.usage` is present and does not state that count; releases before this change require
both counts. The schema lists
OpenTelemetry's `generate_content`; releases before this change reject that name.
`nova validate` does not check these records.

**Recorded by NovaFabric at ingest:**

- `run_id`, record ids, `metadata.otlp.ingested_at`, `capture_mode: otel-import`,
  `metadata.capture_level: ingested-otlp` and the span counts
- the per-file `evidence_digests` (SHA-256), the seal, and `redaction-proof.json`
- `host` and `env.lock`: these describe the **importing** machine, not the one that ran
  the agent. `metadata.otlp.environment_scope: importer` says so in the capsule
  (experimental)

**What the capsule says was filled in** (experimental). `metadata.otlp.filled_fields` is a
JSON list of the fields that hold a value NovaFabric wrote and the export did not give. A
capsule imported by an earlier release has no list, which means unknown, not nothing. The
names are:

| Name | Listed when |
|---|---|
| `manifest.working_directory`, `manifest.mutating_tool_count` | every import |
| `manifest.created_at`, `manifest.finished_at` | no call states a start time, or an end time |
| `manifest.duration_ms` | it is `0` because the times are missing or end before they start |
| `model_call.semconv_version` | there is a model call: the version is that of NovaFabric's names |
| `model_call.gen_ai.operation.name` | a span states no operation, so `chat` is written |
| `tool_call.tool_name` | a span states no tool name, so its span name, or `unknown`, is used |
| `tool_call.tool_version`, `tool_call.tool_provider`, `tool_call.mutation_class` | there is a tool call: each is `unknown` |
| `guardrail_event.timestamp_utc` | a guardrail span has no time, so the ingest time is used |

It does not list what NovaFabric adds for itself (ids, digests, the trace spans, null
references), nor a sender's value that is only copied under another name.

**Manifest fields that look like observations but are not** *(works today)*:

| Field | What it is |
|---|---|
| `status` | Derived: `success` when nothing in the table of failed, missing, repeated and malformed spans below applies, otherwise `partial`. `success` does **not** say the operations did what they were meant to |
| `working_directory` | A fixed NovaFabric placeholder, `(otlp-import)`. The directory the agent ran in is unknown |
| `mutating_tool_count` | Always `0`. Ingest does not decide whether a tool changes anything, so `0` is **not** evidence that none did |
| `command`, `inputs`, `outputs` | Empty because an import carries none, not because the run had none |
| `created_at`, `finished_at`, `duration_ms` | From the earliest start and latest end of the mapped calls. With no start time, `created_at` is the earliest end time, or the ingest time if there is none either; with no end time, `finished_at` equals `created_at`; `duration_ms` is then `0` |
| the records in `trace.jsonl`; the first is named by `trace_root_span_id` | A root span **NovaFabric makes itself**, named `novafabric.otlp_ingest`, to record the import. It is not a span from the export: its `status` is `error` when the run is `partial` and `ok` when it is `success`, and its attributes are the capture level and the span counts. A mixed export adds the grouping spans described in the table below, also made by NovaFabric |

**Unavailable** (not recorded, and not guessed): the command line and process output, span
and parent ids, anything the exporter sampled out or never emitted, and whether the trace is
complete. A span with no end time gets no `finished_at` and no `duration_ms`.
**Estimated:** nothing. Ingest computes no estimate; a cost figure derived later is not part
of what the export reported.

**Failed, missing, repeated and malformed spans (experimental).** The run is `success` only
when nothing below applies. Otherwise it is `partial` and `metadata.otlp.status_reasons`
lists the codes, comma separated; the codes hold no value from the export.

| In the export | In the capsule |
|---|---|
| Any span, recorded or not, with status `ERROR` or an `error.type` attribute | A recorded call is `error`. Run: `span_error`. The run is `partial`, not `failed`, because the export does not say whether the agent recovered |
| A span whose `attributes` is not a list, or that has an entry without a `key` (absent and `null` mean none) | What cannot be read is left out, so the span may count as skipped. Run: `span_attributes_invalid` |
| A span with no usable end time, an end before its start, or a status code OTLP does not define (including `true`, `2.0` and `null`) | A model call is `partial`, a tool call `error` (its schema has no `partial`), both with `error.type: OTLPOutcomeUnknown`. Run: `span_end_missing`, `span_end_before_start`, `span_status_unrecognised` |
| A `startTimeUnixNano` or `endTimeUnixNano` that is not a whole number of nanoseconds a date can hold (text, a fraction, `true`, negative, out of range). Absent, `null` and `0` mean unset, not malformed | That time is not recorded. Run: `span_start_invalid`, `span_end_invalid`. A malformed end also makes the call `partial` or `error`, as above |
| A span with `novafabric.outcome: partial` (written by `--emit-otel-genai`) | A model call is `partial`, a tool call `error`. Run: `span_partial`. The attribute never makes a span successful |
| A span nobody is named for: its resource has no `service.name`, its instrumentation scope has no name, and it does not carry NovaFabric's own `novafabric.mapping_version`. The OpenTelemetry SDKs set at least a scope name, so this is an export written or rewritten by hand | Run: `source_missing`, and `metadata.otlp.producers` does not list it |
| A span names a parent that is not in the export (unless its `flags` say the parent is remote) | Run: `parent_span_missing`. A run split across several exports gives this |
| A model asked for a tool call and no tool span has that call id (without an id: that tool name). A tool span with that id and another `gen_ai.tool.name` does not count: nothing shows that it is the call asked for | Run: `tool_outcome_missing`. Tool spans that carry no call id give this too. So does a producer that names a tool one way to the model and another way on its span |
| A later model turn that reuses a call id and tool name, where every tool span for them ended before that turn's span started | Those spans are not its outcome. Run: `tool_outcome_missing`. It compares the two spans' own times, so clocks that disagree between services can give this too |
| Two model turns under one call id and tool name that the times cannot tell apart: the spans overlap, a time is missing, or it is the earlier turn's tool span that is absent | **Not noticed:** one tool span answers both, so the run can read `success` |
| More requested tool calls in one attribute than ingest reads | Run: `tool_requests_truncated` |
| A tool call under the Vercel AI SDK `LegacyOpenTelemetry` names (`ai.toolCall.*`, `ai.response.toolCalls`) | No tool call record: ingest does not map these names. Run: `tool_call_not_recorded` |
| The same span again in one request: same trace id, same span id, same content, under the same resource and instrumentation scope (a retry inside a collector gives this) | One call. The copies left out are counted in `metadata.otlp.spans_repeated`; the run's status does not change |
| Different spans with one trace id and span id, or a repeated span without a trace id | All are recorded, because nothing shows which one is right, so token and call totals may be too high. Run: `duplicate_span_id`, and the server logs a warning. The calls concerned have one `parent_span_id`, a `novafabric.otlp_ingest.shared_span_id` span in `trace.jsonl` |
| More than one trace id, or more than one `gen_ai.conversation.id` or `session.id` | **One** capsule holding all of them (by default; see "One capsule per trace" below). Run: `multiple_traces`, `multiple_sessions`. With several trace ids, `metadata.otlp.trace_count` says how many, and `trace.jsonl` has one `novafabric.otlp_ingest.trace` span per trace that has a call, with that trace's own times; each call's `parent_span_id` names its trace's span. The manifest's `duration_ms`, the token totals and `otlp.agent_name` do not separate them, and a guardrail record does not say which trace it is from. A collector that batches unrelated traces gives this |
| A span with an end time and no status | `success`: OpenTelemetry leaves the status unset on a normal end. It does **not** show the operation did what it was meant to |
| A span that is left out and that nothing else points at | Its call is absent. Nothing reports the gap |
| One trace sent in several requests | One capsule per request, never joined; for MLflow, [its trace id](integrations/mlflow.md#which-trace-a-capsule-came-from) shows which belong together. A part whose parent span is in another request says `parent_span_missing`; a part that names no absent parent, such as the first one, can read `success`, and nothing in it says that more of the trace exists |
| A span link (`links`) | Not followed and not kept, whether it names a span of this export, of another capsule or of nothing. `metadata.otlp.span_links_not_kept` says how many there were; the run's status does not change |
| An attribute that names a run or a capsule (`novafabric.run_id`, …) | Not used: the capsule gets its own new `run_id` and no parent run. The attribute is kept like any other unknown one, as something the sender said |
| A NeMo Guardrails rail span with `rail.stop` true: the rail blocked the request | A `GuardrailEvaluated` record in `guardrail_events.jsonl`, outcome `blocked`. Run: `guardrail_blocked` |
| A NeMo Guardrails rail span that failed, has no usable end time, or whose `rail.stop` is not `true` or `false` | The same record, outcome `error`. Run: `guardrail_outcome_unknown` |
| An OpenInference `GUARDRAIL` span whose producer reports that it stopped the request | The same record, outcome `blocked`. Run: `guardrail_blocked` |
| An OpenInference `GUARDRAIL` span that failed, or reports neither a pass nor a block | The same record, outcome `error`; `details.reason` is `no_verdict_reported` if nothing reports a failure. Run: `guardrail_outcome_unknown` |
| An OpenInference `GUARDRAIL` span whose producer reports a pass | Counted as not ingested; no model call is recorded for it |
| Spans out of order | The same calls, written in export order |
| A token count that is text, negative or fractional | Not recorded as usage; kept under `otlp.unmapped` |
| `NaN` or `Infinity` | The string `"NaN"`, `"Infinity"` or `"-Infinity"`. In a numeric model-call field (such as `temperature`) the string is not written under that name: by default only its length and keyed digest are kept, under `otlp.content_withheld` |
| An attribute value nested more than 32 levels, or a body that is not valid JSON or protobuf | The whole export is refused with HTTP 400; nothing is written |

**Which producer versions the mapping was tested with (experimental).** Producers rename
attributes between versions, so reading a version nobody tested is a guess. Two manifest fields
say so; neither changes the run's `status` (a span that names no source at all does, see
`source_missing` above):

- `metadata.otlp.producers`: a JSON list of the instrumentation scopes that sent the spans, as
  `name@version` (at most 16 entries; the last then says how many more).
- `metadata.otlp.producer_support`:

| Value | Meaning |
|---|---|
| `tested` | Every scope is one whose real output is a fixture in this repository: `@mastra/otel-exporter` 1.6.5, `langfuse-sdk` 5.3.0 (Python), `nemo-guardrails` and `nemo_guardrails` 0.25.0, or NovaFabric's own exporter at the current mapping version |
| `untested` | At least one scope has another name or version. **The mapping is a guess for its spans**: a call may be missing or a field misread |
| `unidentified` | At least one span does not say which version produced it (no scope, no version, or a version that is not the producer's), so nothing can be said. NeMo Relay, NeMo Agent Toolkit and the Vercel AI SDK give this, although releases of them were tested |

All spans count, also the skipped ones, because a renamed attribute makes a span look like one
that is not a GenAI span. `tested` covers the named scope, not what else was installed with it.

**Which schema version the export states (experimental).** An OTLP scope block can state the
semantic-convention version of its spans as a `schemaUrl`. The mapping reads the GenAI names of
version 1.30.0 (`https://opentelemetry.io/schemas/1.30.0`). Spans under another URL, or under
none, are read with the same names, so a renamed attribute can be missed. The capsule says so;
nothing is refused and the run's `status` does not change.

- `metadata.otlp.schema_url_missing_spans`: how many spans are in a block that states no URL
  (none, empty, or not text). Many exporters state none.
- `metadata.otlp.schema_urls_unknown`: a JSON list, in ASCII, of the other URLs stated (at most
  16 entries; the last then says how many more). Each is the sender's text: searched for
  secrets and cut to 256 characters like a name.

Only the `schemaUrl` of a `scopeSpans` block counts: the one on `resourceSpans` describes the
resource.

The HTTP response of `nova serve` repeats both for the whole request, as `schema_urls_unknown`
(a list) and `schema_url_missing_spans` (a number); each is absent when there is nothing to say.
With one capsule per trace (below), the response names a shared URL once and keeps the same 16
entries; a URL that several capsules left unlisted is counted once for each in "and N more".

**An export with no GenAI span** and no agentic-run approval (experimental) writes no capsule. The answer is still `200`,
with `"spans_ingested": 0` and the OTLP field `partialSuccess`: `rejectedSpans` is the number of
spans in the request and `errorMessage` says that none was imported. The server logs one warning
with the counts, without span names. A collector that also sends ordinary spans to this endpoint
will therefore report them as rejected. An export with no span at all has no `partialSuccess`.

A [Langfuse import](integrations/langfuse-import.md) (experimental) can add `langfuse_*` codes
for a read that was not complete.

**One capsule per trace (experimental).** An OTLP request is a transport batch, not a run: a
collector may put unrelated traces into one. Start the server with
`NOVA_OTLP_SPLIT_TRACES=1` to give each trace its own capsule. It is off by default, the value
must be `1`, and a request cannot change it.

- Spans are grouped by `traceId`; spans without one (or with the all-zero id) form one group.
  Trace and span ids are hex, so ingest compares them without regard to letter case, here and
  in the table above. Each group with at least one GenAI span gets its own capsule, and the statuses and reasons in
  the table above are evaluated inside the group.
- Sessions do not split: a trace with two session ids keeps `multiple_sessions`.
- A request with more than 32 trace ids is not split. It becomes one capsule, `partial` with
  `multiple_traces`, as with the setting off. Nothing is refused or dropped.
- A trace sent in two requests stays two capsules. Capsules are never appended to.
- The same request sent again does not make a second capsule; see "A request that is sent
  again" below.
- Resource attributes are not a split key: two tenants' traces in one request are kept apart
  only if their trace ids differ.

The response adds `capsules`, one entry per capsule in the order of each trace's first span.
With the setting off it has one entry.

```json
"capsules": [
  {"capsule_id": "01J...", "status": "success", "status_reasons": [],
   "model_call_count": 1, "tool_call_count": 2, "sealed": true}
]
```

The other fields cover the whole request: the counts are totals of what was written, `sealed`
is true only if every capsule is sealed, and `finalization_error` is about the first one that
could not be finalized. It names the capsule and an error reference; the reason is in the server
log under that reference, and in the capsule's `metadata.finalization_error`.
**`capsule_id` is only the first written capsule's**, so a client that reads nothing else sees
one of several capsules. A response never names a capsule that was not written: a capsule that
could not be written is an entry with `"capsule_id": null` and a `write_error`, and the server
log names the id that was attempted. The request is still a 200 if at least one capsule was
written, so that the exporter does not send the written ones again; if none was written it is
a 500. When a capsule was not written, the JSON answer also carries the OTLP field
`partialSuccess`, with `rejectedSpans` and an `errorMessage`. The answer is JSON also for a
protobuf request, so a protobuf exporter may not read it.
**Check `write_error` or `partialSuccess`: a 200 is not proof that every trace was stored.**

**A request that is sent again (experimental).** An exporter that gets no answer in time sends
the same request again. `nova serve` recognises it and answers with the capsules it already
made: a normal success, with `received_again` saying how often the request came before.

- *Same* means the same bytes after gunzip, from the same token, in the same encoding, with the
  same capsule directory, split setting and content mode. An exporter that regroups its spans
  sends another request, and that makes a new capsule. So does a changed token: two senders
  are never told about each other's requests.
- The manifest holds `metadata.otlp.request_digest`, a keyed digest like the content digests. An
  unsealed capsule also counts the later copies in `metadata.otlp.request_received_again`. A
  sealed capsule is never changed; the server log names it each time. The same holds for a capsule
  that a legal hold or a WORM lock covers, and when the audit log cannot take the
  `capsule.rewrite` entry that each count leaves. The sender gets the same answer in every case.
- Copies that arrive together make one capsule: the later ones wait, at most 60 seconds, and then
  get a 503, which exporters retry.
- If the first attempt failed or the server was killed, the retry writes what is missing. Files a
  killed attempt left behind stay for `nova doctor --recover`.
- **If the capsule was deleted, by retention, erasure or hand, it is not written again.** The
  answer is still a success, with `{"capsule_id": null, "deleted": true}` for that capsule, so
  that an automatic retry does not bring back what somebody removed. To import the data again on
  purpose, send it with another token. This is not an erasure control: the same spans in another
  request are ingested.
- The index is `$NOVAFABRIC_HOME/otlp-requests/`. It holds digests, capsule ids and counts, and the
  newest 100,000 requests. A request older than that, or sent after the index was lost, is new. If
  the index or the digest key cannot be used, ingest goes on without this check and logs a warning.

Each capsule is scanned, sealed and, with a timestamp authority configured, timestamped on its
own, one after another, before the request is answered. A split request therefore takes
several times as long as the same spans in one capsule, and can exceed an exporter's timeout;
the exporter's retry then waits for the first attempt and gets its capsules. Lower the
exporter's batch size or raise its timeout.

Measured on an AWS c7i.8xlarge (32 vCPU), one request at a time, four spans per trace, sealed
with a local `nova seal init` key; median of 30 requests, one run. The timestamp authority (TSA)
was a local `openssl ts` one on the same machine, so a real authority adds a network round trip
per capsule.

| Traces in the request | 1 | 8 | 32 |
|---|---|---|---|
| Split on, no TSA | 0.27 s | 2.3 s | 8.9 s |
| Split on, local TSA | 0.31 s | 2.5 s | 9.9 s |
| Split off (one capsule), no TSA | 0.27 s | 0.35 s | 0.59 s |
| Split off (one capsule), local TSA | 0.30 s | 0.38 s | 0.61 s |

Each capsule costs about 0.27 s (0.3 s with a TSA), so a split request takes about that long
per trace. **In practice, send at most about 30 split traces per request** if the exporter keeps
its default 10 s timeout, with a TSA as in the table (32 traces took 9.9 s there, and the
slowest 5% over 10 s). Past that, or on slower hardware, raise the exporter's timeout above the
time the request needs. A real remote TSA, concurrent requests, larger spans and slower hardware
were not measured.
Reproduce with `uv run python benchmarks/otlp_split_latency.py`.

**Size and time.** Both OTLP routes refuse a body over 16 MiB, and the trace route one of more
than 100,000 spans or 1,000,000 list items. Both refuse a JSON body of more than 1,250,000
objects and arrays, before it is parsed. Measured on one 12-thread
laptop (three runs per size, signing off): 1,000 spans (0.36 MiB) took 0.7 s; 10,000
(3.6 MiB) 4.4 s; 40,000 (14.5 MiB) about 18 s and 99 MiB of extra memory, giving an 11 MiB
capsule. An OTLP exporter's default timeout is 10 s, so keep batches well below the cap: a
retry of an export the server already accepted makes a second capsule.

`tests/otel/test_synthetic_agent_evidence.py` runs one synthetic agent trace from export to
offline verification against an expected outcome written by hand
(`tests/fixtures/otlp/synthetic-agent/`).

For a TypeScript agent built with the Vercel AI SDK, see
[what was checked and what the import leaves out](integrations/typescript-ai-sdk.md)
(experimental).

Content attributes are stored only at `NOVA_CAPTURE_LEVEL=forensic` or `air_gapped`, and
only when the export carries them. The usual secret scan runs before the capsule is
finalized and rewrites matches, so a stored value can differ from the export; it is not a
general PII filter.

Both OTLP routes accept `Content-Encoding: gzip` (**experimental**), which many exporters
send by default. The 16 MiB cap applies to the bytes sent and to the decompressed bytes
(413 past either). A gzip body must be a single member (400 otherwise), and any other
encoding is a 415 that names it.

Standalone OTLP *logs* (`resourceLogs`) are ingested by `POST /api/otlp/v1/logs`
(**experimental**, ADR-0293; OTLP/JSON, or OTLP/protobuf with the `otlp` extra). They are
**not** written into any capsule — a sealed capsule is never amended — but appended to a
separate sidecar store, `$NOVAFABRIC_OTLP_LOG_DIR` (default `$NOVAFABRIC_HOME/otlp-logs`), one
JSONL stream per run (`novafabric.run_id` attribute), else per trace id, else per UTC day.
Each record notes whether its run's capsule was `sealed`, `unsealed` or `absent` when the
log arrived. The sidecar is correlation data, not sealed evidence. Deleting or purging a run
removes its per-run stream; streams per trace id or day, and records that arrive later, stay.
Capsule stores that share one log store can lose a stream when a copied capsule is deleted.
By default only
metadata is kept: times, severity (mapped to `log_level` exactly as above), ids,
`service.name`, attribute keys, and the body's type, length and keyed digest
(`body.content_digest`: HMAC-SHA-256 under this installation's content-digest key, so
digests are comparable only within one installation, under one `key_id`). Set
`NOVAFABRIC_OTLP_LOGS_STORE_BODY=1` to also keep body text and attribute values, redacted
with the capture secret rules and truncated. Attribute keys, severity text, service and event names
are always redacted; one over 4,096 characters, and each further one once a request's names reach
131,072 characters, is kept as `[withheld: N characters]` and counted in the answer's
`names_withheld` (experimental). An e-mail address, a UUID and a run of hex digits in an
attribute key are masked as trace ingest masks them (experimental). Bounds: 16 MiB per request, 10 000 records per
request, 1,250,000 objects and arrays in a JSON body or 1,000,000 list items in a protobuf one,
both counted before it is read, 64 MiB per stream file, and 100,000 stream files or 4 GiB in the whole
store; records over one of the last three come back as OTLP `partialSuccess.rejectedLogRecords`.
Nothing is removed to make room: delete or move old stream files to receive more.

Example (the ingest function the route calls, run against a temporary directory; a record
carrying a `novafabric.run_id` resource attribute lands in that run's stream, metadata only):

```text
runs/01RUNEXAMPLE00000000000001.jsonl
{"schema": "novafabric/otlp-log-record/v0", "run_id": "01RUNEXAMPLE00000000000001",
 "service_name": "agent-svc", "severity_number": 17, "log_level": "error",
 "time": "2026-09-21T14:13:20.000000Z", "attribute_keys": [],
 "body": {"type": "string", "bytes": 17,
          "content_digest": {"alg": "hmac-sha256", "key_id": "3f2a...", "digest": "9C41..."}}, ...}
```

Records written by earlier versions carry `"sha256"` (a plain SHA-256) in place of
`content_digest`; they are not rewritten and are still read. The two never match for the
same body, so do not compare them. If the key cannot be read or created, `digest` is `null`
with a `reason` and the record is still stored.

The body text itself is absent (only its length and keyed digest) until you set
`NOVAFABRIC_OTLP_LOGS_STORE_BODY=1`. With it on, each request that stores records appends one
`otlp.logs.ingest.content_stored` record to the dashboard audit log, with counts only
(experimental). Operator settings are in the
[operator guide](operator-guide.md#capture); the route is in the
[API reference](api-reference.md).

**Secrets are redacted before the capsule is finalized.** A secret scanner
rewrites matches in place as `[REDACTED:rule-id]` and writes
`redaction-proof.json` before the capsule closes. It scans every file in the
capsule: the call and event streams, `env.lock`, `assets.jsonl`,
`lineage.jsonl`, everything under `inputs/` and `outputs/`, and the manifest. A
folder it cannot read is named in the proof as skipped. A
final pass rescans the finished capsule before it is digested and sealed. The
rule pack matches known key formats (LLM providers, vector stores, AWS, GitHub,
NovaFabric's own keys), URL passwords and a value directly after a name such as
`password=` when it has 8 characters or more, a digit and a letter; a secret in a
format it does not know is not detected — for example a password of only letters.
The full list is in [what the scanner does not detect](architecture/run-capsule.md#what-the-scanner-detects-and-what-it-does-not),
so read a clean proof as "scanned", not "secret-free". A capsule that lacks this
proof is invalid to `nova validate` and cannot be exported as an Evidence
Bundle — redaction is a precondition of trust, not an afterthought.

---

### SDK decorator (in-process capture)

Use `@agent` when you own the entry point and want to capture without a
subprocess wrapper. The decorator installs capture hooks before calling the
function and removes them afterward — even if the function raises.

```python
from novafabric.sdk.agent import agent

@agent(name="research-agent", version="0.1.0", capsule_dir="capsules/")
def run():
    # openai, anthropic, httpx calls made here are auto-captured
    response = client.chat.completions.create(
        model="gpt-4o",
        messages=[{"role": "user", "content": "Hello"}],
    )
    return response

run()
```

The capsule structure is the same as `nova capture`'s, with one difference: the
decorator runs inside your process, so the capsule records `capture_mode:
sdk-decorator` and a label (`@agent:<name>@<version>`) instead of a command.
`nova replay --mode mocked` re-runs it only from the process invocation it also
records, when every replay guard passes (experimental, ADR-0306 Q7 — see [Which
capsules each mode accepts](architecture/replay-modes.md#which-capsules-each-mode-accepts)); otherwise it is refused
(`CapsuleNotReplayable`, exit 1);
`forensic` and `semantic` replay, `nova diff` and `nova validate` work as usual.
`capsule_dir` is a capsule store, like `nova capture --output-dir`: every call
writes its own capsule to `capsules/<run_id>/`. Without `capsule_dir`,
the decorator emits OTel spans only — no capsule is written. This is the
original v0.1 observability mode and is still useful if you only need traces.

**Same finalization as `nova capture` (since v0.105.0).** The capsule goes
through the same secret scan, manifest redaction, residual pass, `lineage.jsonl`
and `evidence_digests`, and it is sealed when a signing profile exists
(`nova seal init`), so `nova verify` checks it like any other capsule. Sealing
stays opt-in. If finalization fails, your function's return value or exception is
unchanged: the capsule is left unsealed and `metadata.finalization_error` says why.
The same holds when an earlier capture step fails (for example, a full disk while
writing `env.lock`): the reason reads `capture incomplete: env.lock: OSError`.
The framework adapters behave the same way when the capsule cannot even be opened
(an unwritable `data_dir`): the call runs uncaptured and the failure is logged.

**Optional record-only tags (experimental, v0.59).** The decorator also accepts
`deployment_environment=` (ADR-0126), `variant=` (ADR-0116, A/B attribution),
and `session_id=`/`session_sequence=` (ADR-0122, multi-turn sessions). Each is
recorded verbatim as an additive optional manifest field, never inferred; the
matching CLI flags and `NOVAFABRIC_*` env vars take precedence. See
[Python API: SDK decorator](python-api.md#sdk-decorator).

See `examples/minimal-agent-run/agent.py` for a complete working example.

**When to use which.** Prefer `nova capture` for anything you can invoke as a
command — it needs zero code changes and works for non-Python subprocesses.
Reach for the `@agent` decorator only when you own the Python entry point and
want capture to live inside the process (for example, inside a long-running
service where spawning a subprocess is awkward).

---

### Runners

`nova capture` delegates subprocess execution to a **runner**. The runner
abstraction is what lets the same capture command target a laptop, a container,
a Kubernetes cluster, or a SLURM batch queue without changing your workload.
Choose one with `--runner`:

```bash
nova capture --runner local python agent.py    # default: runs on this machine
nova capture --runner docker \
  --runner-option image=myorg/agent-runtime:latest \
  python agent.py
nova capture --runner kubernetes \
  --runner-option image=myorg/agent-runtime:latest \
  --runner-option namespace=ml-jobs \
  python agent.py
nova capture --runner slurm \
  --runner-option partition=gpu \
  python train.py
```

> **One thing does change with the workload: its environment.** `--runner local`
> runs as you, on your machine, and keeps your full environment. Every other
> runner sends the workload somewhere else, so it receives **only** `NOVAFABRIC_*`
> variables — plus `PATH` for `slurm`, and anything you name explicitly in
> `extra_env` for `docker`, `kubernetes`, `slurm`, `lsf` and `pbs`:
>
> ```bash
> nova capture --runner kubernetes \
>   --runner-option image=myorg/agent-runtime:latest \
>   --runner-option namespace=ml-jobs \
>   --runner-option extra_env=LOG_LEVEL=debug \
>   python agent.py
> ```
>
> Credentials do not belong in `extra_env`. A value typed on the command line is in
> `nova capture`'s argv, readable with `ps` by every user on the host for the whole
> run; it is then stored in the Kubernetes `Job` object, in `docker inspect`, or with
> the SLURM/LSF job script (which `slurm` and `lsf` pipe to the scheduler on stdin,
> never on a command line). On Kubernetes use `secret_env` (experimental),
> `--runner-option secret_env=NAME=SECRET:KEY`, which references a `Secret` in the
> Job's namespace instead of carrying the value. See [`operator-guide.md`](operator-guide.md) §3.3–3.4,
> ADR-0270 and ADR-0311.

> **`--runner kubernetes` records no model or tool calls** (experimental): it puts no capture
> hooks into the pod. The capsule says `metadata.wire_capture: unavailable`, so a call count of
> `0` does not mean that no call was made. To record the calls, run
> [`nova capture` inside your own Job](operator-guide.md#nova-capture-inside-the-pod-experimental).

Pass runner-specific options with `--runner-option key=value` (repeatable). All
runners are non-privileged by design — see the enforcement notes per runner.

**What the capsule records about where the run happened** (experimental, since v0.105.0,
ADR-0307). `capsule.yaml` names the runner under `host.runner.name`. For `docker` and
`kubernetes` it also records the image you passed and the digest the runtime actually
resolved it to:

```yaml
host:
  runner:
    name: docker
    image:
      reference: python:3.12-slim
      image_id: sha256:…
      repo_digests: [docker.io/library/python@sha256:…]
      resolved_by: docker-image-inspect
```

When no digest can be resolved, `image` carries `unresolved_reason` instead; a digest is
never inferred from the tag. When `nova capture` runs inside a Slurm job, or you use
`--runner slurm`, `host.slurm` records the job id (plus array ids, partition, cluster, node
count and restart count when Slurm sets them). Node names are recorded only as a hash, the same way the hostname
is. The environment lock still describes the machine that ran `nova`, not the container.
Every field, and what is not recorded:
[run-capsule.md](architecture/run-capsule.md#hostrunner-and-hostslurm-experimental-adr-0307).

---

### Capturing a framework agent without `nova capture`

A runner captures a *command*. If your agent is a framework object inside a
Python process, wrap it instead — each invocation writes its own Run Capsule,
and the wire-level hooks record the model calls the framework makes.

```python
from novafabric.adapters import wrap_llamaindex, wrap_pydantic_ai, wrap_haystack, wrap_smolagents

engine = wrap_llamaindex(index.as_query_engine())   # LlamaIndex
agent  = wrap_pydantic_ai(agent, run_name="support-bot")  # Pydantic AI
pipe   = wrap_haystack(pipe, run_name="rag-qa")     # Haystack
smol   = wrap_smolagents(smol, run_name="stock-bot")  # Hugging Face smolagents (experimental, new in v0.109.0)
```

Each wrapper patches the entry point **in place** and returns the same object, so
existing references keep working (LangGraph's `wrap_langgraph` is the exception: it
returns a wrapper, so use the returned object). Streaming calls are captured too
(experimental): LangGraph `stream` / `astream`, LlamaIndex `stream_chat` / `astream_chat`
and `streaming=True` query engines, Pydantic AI `run_stream` / `iter`. The capsule stays open until the stream ends and records
`status: partial` (with `metadata.partial_reason`) when a stream is abandoned or cancelled
before it finishes — see [`cli-reference.md`](cli-reference.md) §Framework Adapters for
exactly what each case records. Install the framework itself (`pip install
llama-index` / `pydantic-ai` / `haystack-ai` / `smolagents`) — these are not NovaFabric extras,
and the `wrap_*` call raises `ImportError` naming the command if the framework is
absent.

Adapters exist for twelve frameworks (the `smolagents` one is new in v0.109.0). Each is importable by name from
`novafabric.adapters`:

| Framework | Entry point | Wraps |
|---|---|---|
| LangGraph | `wrap_langgraph(graph)` | a compiled graph |
| AutoGen | `wrap_autogen(agent)` | an agent (`initiate_chat`, `a_initiate_chat`; `run` / `run_iter` and their async twins, with or without a recipient) |
| CrewAI | `wrap_crewai(crew)` | a crew (`kickoff`, `kickoff_async`, `akickoff`; the `*_for_each*` fan-outs write one capsule per input) |
| DSPy | `wrap_dspy(program)` | a program (`forward` / `__call__`, `aforward` / `acall`) |
| LlamaIndex | `wrap_llamaindex(engine)` | a query/chat engine or agent |
| Pydantic AI | `wrap_pydantic_ai(agent)` | an `Agent` |
| Haystack | `wrap_haystack(pipeline)` | a `Pipeline` |
| Hugging Face smolagents (experimental, new in v0.109.0) | `wrap_smolagents(agent)` | a `CodeAgent` / `ToolCallingAgent` (`run`); see [Hugging Face](integrations/huggingface.md) |
| OpenAI Agents SDK | `register_openai_agents()` | registers a trace processor |
| Google ADK | `make_google_adk_plugin()` | returns a plugin |
| AWS Bedrock AgentCore | `wrap_bedrock_agentcore(client)` | a boto3 `bedrock-agentcore` client (experimental) or a `bedrock-agent-runtime` client for Bedrock Agents Classic (returns a wrapped client) |
| A2A SDK | `make_a2a_interceptor()` | returns an interceptor |

The OpenAI Agents SDK, Google ADK and A2A entry points are not wrappers — they hook the framework's own extension point
(ADR-0078) rather than patching a method. A wrapper patches the listed methods on the object you pass and returns the
same object; the patched methods take exactly the arguments the framework's do, positional ones included, and each
call (sync or async) is one capsule — a captured call that makes another, such as `kickoff_async` running `kickoff`,
records into the outer capsule.

An A2A call that raises is recorded as a `failure` at once. An A2A stream you stop reading ends without
the framework telling the adapter and is closed when the task that made it ends, as `status: partial` with
`metadata.partial_reason` `cancelled` or `no_final_response`. A Google ADK run that you cancel or stop
reading before it finishes, or that ends without an answer, is `partial` as well
([ADK statuses](cli-reference.md)). An A2A call whose task
is still running or waiting for you when the response arrives is `partial` too, not a
success ([A2A statuses](cli-reference.md)).

**Evidence and sealing (since v0.105.0).** Every adapter finalizes its
capsule through the same path as `nova capture`: secret scan, manifest redaction,
residual pass, `lineage.jsonl`, `evidence_digests`, and a seal when a signing
profile exists (opt-in), so `nova verify` works on an adapter capsule. Configured
maskers (`nova capture --masker`) do not run in-process. A finalization failure
never breaks the framework call: the capsule is left unsealed and
`metadata.finalization_error` records why.

**Where adapter capsules land, and how to refer to them.** An adapter writes to the
`data_dir` you pass it; with none, to `$NOVAFABRIC_HOME/runs/<run-id>/` when
`NOVAFABRIC_HOME` is set, otherwise to `./.novafabric/runs/<run-id>/` under the
working directory. That is **not** where `nova capture` writes
(`$NOVAFABRIC_CAPSULE_DIR`, default `~/.novafabric/capsules/`). A capsule path
always works (`nova replay .novafabric/runs/<run-id>/ --mode forensic`). Since v0.105.0
(v0.104.0 resolved a bare id in the capture store only) the bare run id
works too: `nova replay`, `nova diff`, `nova validate` and every other command that
takes a run id also look in those two adapter defaults, print a `note:` on stderr
naming the directory the capsule was found in, and fail with an error listing both
paths if the same id exists in two of them. Passing `--capsule-dir` to a command
that has it searches only that directory.

**Replaying an adapter capsule** (experimental, new in v0.109.0 — ADR-0306 open question 7).
An adapter capsule is captured inside a framework call, so it records `capture_mode:
sdk-decorator` and a `@framework:name` label, not a command. Every adapter (and
`@agent`) now also records how its process was started — the `process_invocation`
facet: the interpreter and arguments, the entry script or `-m` module and its SHA-256,
the working directory and the run's ordinal in its process. `nova replay --mode mocked`
re-runs that invocation in the recorded working directory, serving the recorded model
and tool calls as for a `nova capture` capsule, **when every guard passes**: the
process was started as `python script.py`, `python -m module` or `python -c …` (not a
REPL, a notebook kernel, a test runner or a known server); no argument was redacted as
a secret; it is the first adapter run of its process; and the entry file is unchanged
since capture. Otherwise the replay is refused up front (`CapsuleNotReplayable`, exit
1) and `error.guard` names the guard that failed; `nova replay --dry-run` prints the
command it would run. During the replay the adapters write no new capsule. The verdict
compares the framework call's recorded outcome and the served call sequence; an
adapter capsule records no process output, so the verdict is at best `not_compared`.
A capsule of the A2A adapter or of a Bedrock agent adapter is the exception: it is never
re-run, because that would call the remote agent again.
Tested end to end with LangGraph only. An adapter capsule written before this change
records no invocation and is refused exactly as before — re-capture it, or capture the
script with `nova capture -- python agent.py`. Full reference: [Which capsules each
mode accepts](architecture/replay-modes.md#which-capsules-each-mode-accepts) and [`cli-reference.md`](cli-reference.md) §Framework
Adapters.

**Google ADK tools in a mocked replay (experimental, since v0.106.0).**
For an ADK agent captured with `nova capture -- python agent.py`, add
`novafabric.adapters.google_adk.make_tool_plugin()` as the **first** plugin of the
`Runner`. Under capture each ADK tool call is recorded (payloads at
`NOVA_CAPTURE_LEVEL=forensic`); under `nova replay` the recorded result is returned
through ADK's documented `before_tool_callback` short-circuit and the tool body never
runs. Unmatched or unservable calls are refused (fail closed), `--permissive` and
`replay.yaml` `tool_overrides` work as for MCP and `record.tool`, and the mutation
class that gates them is declared in `make_tool_plugin({...})`. A capsule from
`make_google_adk_plugin()` is re-run only from its recorded process invocation when
every guard passes (ADR-0306 open question 7, experimental, not tested end to end for
ADK). Details: [`cli-reference.md`](cli-reference.md) §Google
ADK adapter and [`architecture/replay-modes.md`](architecture/replay-modes.md).

**OpenAI Agents SDK tools in a mocked replay (experimental, since v0.106.0).**
For an Agents SDK workload captured with `nova capture -- python agent.py`, pass the
agent's tools through `novafabric.adapters.openai_agents.wrap_tools([...], {"tool": "read-only"})`.
Under capture each function-tool call is recorded (payloads at
`NOVA_CAPTURE_LEVEL=forensic`); under `nova replay` the recorded result is returned and the
tool body never runs. Unmatched or unservable calls are refused (fail closed), and the
mutation class that gates `--permissive` and `replay.yaml` `allow: true` is declared in
`wrap_tools`. **Limits:** the Agents SDK has no documented way to skip a tool, so this
replaces `FunctionTool.on_invoke_tool` — an undocumented seam, checked against
`openai-agents` 0.17.x only; tools you do not pass through `wrap_tools` are observed
through a separate private SDK helper since v0.109.0 (experimental, see
[`cli-reference.md`](cli-reference.md)) and run live if a release renames it; and
capsules from `register()` stay non-replayable (pseudo-command). Details:
[`cli-reference.md`](cli-reference.md) §Agents SDK tool seam.

**Pydantic AI tools in a mocked replay (experimental).**
For a Pydantic AI agent captured with `nova capture -- python agent.py`, pass
`capabilities=[novafabric.adapters.pydantic_ai.make_tool_capability({"tool": "read-only"})]`
to the `Agent`. Each function-tool call is recorded (payloads at `NOVA_CAPTURE_LEVEL=forensic`);
under `nova replay` the recorded result is returned and the tool body never runs. Unmatched or
unservable calls are refused. Limits: [`cli-reference.md`](cli-reference.md) §Pydantic AI adapter.

**LangChain / LangGraph tools in a mocked replay (experimental, new in v0.109.0).**
For a LangChain or LangGraph workload captured with `nova capture -- python agent.py`,
pass the tools through `novafabric.adapters.langchain_tools.wrap_tools([...], {"tool": "read-only"})`
and give the result to both `bind_tools` and `ToolNode`. Under capture each tool call is
recorded (payloads at `NOVA_CAPTURE_LEVEL=forensic`); under `nova replay` the recorded
body result is returned — LangChain still builds the `ToolMessage` — and the tool body
never runs. A tool that returns a `ToolMessage` with `status="error"` is recorded as
`status: error` and is still served (experimental). Unmatched or unservable calls are refused (fail closed), and the mutation class
that gates `--permissive` and `replay.yaml` `allow: true` is declared in `wrap_tools`.
**Limits:** LangChain has no hook that can answer a call for every caller, so each copy's
class is a generated subclass of the tool's class — NovaFabric's construction, checked
against `langchain-core` 1.8.3 and `langgraph` 1.2.23 only; a tool that returns a LangGraph
`Command` (state update) is served only when it can be rebuilt exactly (no `Send`, JSON
values and `ToolMessage`s only; experimental, new in v0.109.0) and only from a `forensic`
capture; tools you do not pass through `wrap_tools` are observed and served the same
way, gated as mutation class `unknown` (ADR-0306 r3, new in v0.109.0); and capsules from
`wrap_langgraph()` are re-run only from a recorded process invocation that passes every
guard. Details: [`cli-reference.md`](cli-reference.md) §LangChain / LangGraph
tool seam.

**`local` (default).** Runs the workload as a local subprocess. Equivalent to
the pre-v0.6 behavior. No additional setup required.

**`docker`.** Runs the workload inside a container. Required option: `image`.
The image must already have NovaFabric installed. The capsule directory is
mounted as a volume at `/novafabric/capsule`; artifacts land on the host
filesystem.

```bash
nova capture --runner docker \
  --runner-option image=myorg/agent-runtime:abc1234 \
  --runner-option network=bridge \
  --runner-option user=1000:1000 \
  python my_agent.py
```

Optional options: `network`, `workdir`, `user`, `extra_volumes`, `extra_env`.
By default the runner passes no `--privileged`, no docker-socket mount and no host
namespace. It does not restrict the options: `network=host` shares the host network
and `extra_volumes` mounts any host path, the Docker socket included.

**`kubernetes`.** Runs the workload as a Kubernetes `Job` via `kubectl`. Required
options: `image`, `namespace`. Optional: `service_account`, `node_selector`,
`resources`. A copy-back with `kubectl cp` is attempted after completion; it fails once
the pod has completed, and the capture's stderr says so.
The job manifest enforces `privileged: false`, `hostNetwork: false`,
`backoffLimit: 0` — no root, no host namespace, no silent retries. A failed status
poll (an API-server blip, a throttled `kubectl`, an expired token) is retried until the
timeout; the count and last error are recorded as `runner_metadata.poll_errors` and
`last_poll_error`. Releases up to v0.107.0 treated one failed poll as the end: they
deleted the still-running Job and reported a timeout.

**`slurm`.** Runs the workload as a SLURM batch job via `sbatch`. Required option:
`partition`. Optional: `account`, `qos`, `time`, `nodes`, `gres`, `mem`,
`constraint`. The capsule directory **must be on a shared filesystem** (NFS,
Lustre, GPFS) visible from every compute node — the runner trusts the shared FS
rather than rsyncing artifacts. This is what makes the shared-filesystem
registry usable as a laptop↔cluster handoff protocol.

```bash
export NOVAFABRIC_SLURM_SHARED_DIR=/home/vagrant  # shared path
nova capture --runner slurm \
  --runner-option partition=gpu \
  --output-dir $NOVAFABRIC_SLURM_SHARED_DIR/runs \
  python train.py
```

> **Prototype.** Multi-node distributed runs recorded as a **parent/child
> capsule tree** under a single `global_run_id` shipped as a prototype in
> v0.10+ (ADR-0039; `nova run new-run-id / validate-distributed / show /
> lineage` — see the [CLI reference](cli-reference.md)). It is implemented and
> tested but not yet validated at target scale. Each single-node `nova capture`
> still produces one capsule with one writer; a one-node run is the degenerate
> case of the distributed model. `nova capture` does not record a rank or a
> `global_run_id`, even when the `NOVAFABRIC_*` variables for them are set.

---

### Customizing the URL registry

The wire-level hooks (`httpx`, `requests`, `aiohttp`, `urllib3`) classify
outbound URLs against a vendored YAML registry. Default coverage includes
OpenAI, Anthropic, Cohere, Together, Mistral, Replicate, AWS Bedrock, and
Ollama on `localhost:11434`. Ollama on another host or port (`OLLAMA_BASE_URL` /
`OLLAMA_HOST`) and a Bedrock endpoint set with `AWS_ENDPOINT_URL_BEDROCK_RUNTIME` /
`AWS_ENDPOINT_URL_BEDROCK` are detected at call time, without an override.

To add a private endpoint or a provider not in the default list, create
`~/.novafabric/url_registry.yaml`. A user-override file replaces the
vendored default entirely — copy any entries you still want from the default
before editing.

```yaml
schema_version: "0.1.0"
patterns:
  - match: "internal-llm.example.com"
    gen_ai_system: "internal-prod"
    transport: "http"
  - match: "api.openai.com"
    gen_ai_system: "openai"
    transport: "http"
  - match: "api.anthropic.com"
    gen_ai_system: "anthropic"
    transport: "http"
```

To override per-invocation:

```bash
NOVAFABRIC_URL_REGISTRY=/path/to/registry.yaml nova capture python agent.py
```

Because the registry is a local, editable file and never hardcodes a hosted
endpoint, you can point every classified call at a private mirror or proxy —
NovaFabric requires no connection to any NovaFabric-operated service.

---

## Inspect and validate

Once you have a capsule, the first thing to do is confirm it is well-formed and
free of leaked secrets. Both checks are CI-friendly and exit non-zero on
failure, so you can wire them into a pipeline.

### nova validate

Validates a capsule directory, an asset YAML spec, or a replay result directory
against their JSON schemas. The command routes automatically based on what
`path` contains.

**Capsule validation:**

```bash
nova validate ~/.novafabric/capsules/01HXAY7M5JZ8R7K4P9DPBYK2WX/
# ✓ Valid capsule: 01HXAY7M5JZ8R7K4P9DPBYK2WX  status=success
```

Checks `capsule.yaml`, `env.lock`, `redaction-proof.json`, `lineage.jsonl`
(if present), and the presence of all required files and directories.

**Asset spec validation** (see [Asset registry](#asset-registry)):

```bash
nova validate my-model.yaml
# ✓ Valid model spec: my-model@1.0.0
```

**Replay result validation:**

```bash
nova validate ~/.novafabric/replays/01HXB.../
# ✓ Valid replay result: 01HXB...  mode=forensic  status=success
```

**Use in CI to gate on capsule integrity:**

```bash
nova capture python agent.py
nova validate ~/.novafabric/capsules/$(ls -t ~/.novafabric/capsules/ | head -1)
```

---

### nova scan-secrets

Read-only inspection of a capsule's `redaction-proof.json`. Reports what the
secret scanner found during capture. Does not modify the capsule — to re-run the
scanner with different strategies, use [nova redact](#nova-redact).

```bash
nova scan-secrets ~/.novafabric/capsules/01HX.../
```

Clean output:

```
✓ 01HXAY7M5JZ8R7K4P9DPBYK2WX: no findings
```

With findings:

```
! 01HXAY7M5JZ8R7K4P9DPBYK2WX: 2 findings (critical=1, high=1, medium=0, low=0)
┏━━━━━━━━━━━━━━━━━┳━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━━━┓
┃ rule_id         ┃ severity ┃ target             ┃ strategy ┃
┡━━━━━━━━━━━━━━━━━╇━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━━━┩
│ openai-api-key  │ critical │ outputs/stdout.txt │ mask     │
│ mistral-api-key │ high     │ outputs/stdout.txt │ mask     │
└─────────────────┴──────────┴────────────────────┴──────────┘
```

Use `--fail-on <severity>` to gate CI on severity level:

```bash
nova scan-secrets <capsule> --fail-on critical    # exits 2 on critical findings
nova scan-secrets <capsule> --fail-on high        # exits 2 on critical or high
```

Exit codes: `0` (clean or below threshold), `1` (missing proof / bad input),
`2` (threshold exceeded).

Use `--json` to emit the full `redaction-proof.json` as parseable JSON to
stdout — useful for piping into `jq` or a CI reporting tool.

### Searching run content (experimental)

**Status: experimental** (ADR-0204, first slice). `nova search` finds runs by
what the agent actually said or did — not just by run id or command:

```bash
nova search "invoice INV-2291"        # which run mentioned this invoice?
nova search "rm -rf"                  # where did an agent run this? (literal)
nova search "429" --status failure    # failed runs that saw a rate limit
nova search --reindex                 # index what `nova capture` wrote; run it first
```

The index lives in the local registry DB (SQLite FTS5, zero new
dependencies) and only ever contains **post-redaction** capsule text, from four files:
`model-calls.jsonl`, `tool-calls.jsonl`, `trace.jsonl` and `capsule.yaml`. What the
workload printed (`outputs/stdout.txt`, `outputs/stderr.txt`) is not indexed.
New capsules are indexed automatically at ingest (`nova serve` /
`nova ingest-capsule`); run `nova search --reindex` once to backfill
capsules captured before this feature. A capsule missing one of those files
simply contributes fewer (or no) content rows; the `minimal` capture level does
not drop any of them today (it is planned, not implemented — see
[`nova policy capture-level`](cli-reference.md#nova-policy-capture-level-set)). All query terms
must match (AND); a trailing `*` does prefix search; FTS5 operators like
`OR`/`NEAR`/`-` are matched literally. The same search is available in the
dashboard API via `GET /api/runs/search?scope=content`, and in the dashboard's Runs tab
under [**Search inside runs**](dashboard.md#search-inside-runs-experimental--adr-0204)
(experimental; no `--stream`, no `--reindex`). Set
`NOVA_CONTENT_INDEX=off` to disable indexing. Postgres server-mode parity
is **planned**; indexing the extended event streams is **planned** (ADR-0204
P2 — the ADR-0209 scanner-coverage prerequisite has shipped; the corpus
stays pinned to the four v0 streams until the P2 slice bumps it). See the
[CLI reference](cli-reference.md#nova-search-experimental-adr-0204).

**Limits on one run** (experimental). To keep its memory use steady, the index
takes at most 32 MiB of text from one run's record files, reads records of up to
16 MiB and 1,000,000 values, and reads a `capsule.yaml` of up to 4 MiB and
125,000 values. The model calls, tool calls and trace of a run share the room, so
a large one does not leave the others out. A run over a limit is **indexed in
part**: what fits is searchable and the rest is not. A record longer than the
64 KiB document limit is searchable up to the cut and counts the same way. The
log names the run.

The runs list applies the same 4 MiB to `capsule.yaml`. A run over it is listed
with status `unreadable`, under its directory name and without call counts, and
every content search reports it, whatever the filters.

A `capsule.yaml` close to these limits is slow to index: one just inside them took
about 12 seconds and 193 MB of peak memory, measured once on a laptop.

A search that covers a partly indexed run **says its results are incomplete** and
names the run, so an empty answer is not proof that the text is absent.
`nova search --reindex` names these runs too. It does not read an indexed run
again: after raising a limit, run `nova search --reindex --all`. After an
upgrade, run it once: a run indexed by an earlier version is not read again on its
own. The settings are in
[Environment variables](#environment-variables).

---

## Replay and diff

This is the core of NovaFabric. Tracing tells you what
happened; replay tells you whether a past run can be re-executed under controlled
conditions, and diff tells you exactly what changed between two runs. Every
replay writes a `replay_result.yaml` report; `mocked` and `intervention` also write a replay
capsule that you can diff against its original, and the capsule checks write none.

### nova replay

Replay or check a captured run. `--mode` offers two **replay modes** (`mocked`, and the
experimental `intervention`, described in [Concepts](concepts.md#intervention-mode-experimental)),
which re-run the workload, and three **capsule checks** (`forensic`, `exact`, `semantic`),
which execute nothing. NovaFabric deliberately does **not** claim byte-exact replay of remote
LLM calls; the mode you choose reflects how much determinism the run actually
supports.

**Forensic mode (recommended as a first step):**

```bash
nova replay ~/.novafabric/capsules/01HX.../ --mode forensic
```

No subprocess is launched, no network calls are made. NovaFabric reads the
manifest, traces, and model calls directly from the capsule. Safe to run in
any context — including on capsules received from colleagues or downloaded from
an artifact store. This is the mode for audit and post-incident review.

**Semantic mode** (read-only similarity analysis):

```bash
nova replay ~/.novafabric/capsules/01HX.../ --mode semantic
```

Computes pairwise text similarity across model call responses using
`difflib.SequenceMatcher`. Returns a `similarity_score` (0.0–1.0). There is no
score with fewer than two responses or none with text (tool-call-only turns), and
none past a [comparison limit](cli-reference.md#nova-replay-capsule), which
exits 1. No subprocess, no network. Useful for checking whether a run's responses are
internally consistent or vary significantly across calls — the pragmatic answer
when the upstream LLM is remote and non-deterministic.

**Exact mode** (eligibility check):

```bash
nova replay ~/.novafabric/capsules/01HX.../ --mode exact
```

Checks whether the capsule meets the requirements for byte-exact replay:
`env.lock` `mode: deterministic` (the legacy `lock_mode` key is still read), a
`gen_ai.request.seed` on every model call, no tool-schema drift, no sign that calls
are missing (a capture gap in `capsule.yaml`, or a lost call or unreadable
`capture-health.json`), and a command to re-run (a framework-adapter capsule is eligible only when its recorded process
invocation passes every replay guard, ADR-0306 Q7).
Returns `exact_eligible` (bool) and a list of `exact_reasons` if not eligible.
No subprocess, no network. Remote LLMs are almost never exact-eligible; this
mode is for local / on-prem / compliance runs where determinism is controllable.

**Mocked mode:**

```bash
nova replay ~/.novafabric/capsules/01HX.../ --mode mocked
```

The original command is re-spawned as a subprocess (Python workloads; what
v0.104.0 served versus v0.105.0 is listed under
[Release scope](architecture/replay-modes.md)). A capsule
that records no command — written by a framework adapter or `@agent`
(`capture_mode: sdk-decorator`), or imported from OpenTelemetry spans — is refused
before anything is spawned (`CapsuleNotReplayable`, exit 1, also under `--dry-run`),
unless it is an adapter capsule whose recorded process invocation passes every guard
(experimental, ADR-0306 Q7; see [Which capsules each mode accepts](architecture/replay-modes.md#which-capsules-each-mode-accepts)).
Capsules of the A2A and Bedrock agent adapters are refused even then: a re-run would call
the remote agent. A program a replay does re-run cannot call one through the A2A SDK
client or LangGraph's `RemoteGraph` either.
Recorded
responses are served, in recorded order, for OpenAI `chat.completions.create`,
OpenAI `responses.create` and Anthropic `messages.create` calls — sync or async,
streamed or not (ADR-0304) — and recorded results for **MCP**
`ClientSession.call_tool` calls (one recorded result per call). **Every other
tool runs live** — HTTP requests, shell commands, file writes, framework-native
tools, functions you did not declare — so run replays of such agents in a sandbox
or against test credentials.

**Declaring your own Python tools** (experimental, since v0.105.0 — ADR-0306 slice 1).
Decorate a tool function with `record.tool` and a mocked replay returns its
recorded result instead of running it:

```python
from novafabric.capture import record

@record.tool(mutation_class="external-side-effect", ignore=("ctx",))
def send_invoice(ctx, customer_id: str, amount_cents: int) -> dict: ...
```

```bash
NOVA_CAPTURE_LEVEL=forensic nova capture python agent.py   # keeps arguments and results
nova replay <run-id>                                       # send_invoice's body does not run
```

The arguments and result are stored only at the `forensic` (or `air_gapped`)
capture level; at the default level the capsule holds digests and the replay
fails with a "re-capture with payload capture enabled" reason. Those digests are
taken after secret redaction, but a secret the rules miss (a short password, a PIN)
still feeds them, so do not decorate tools that take credentials at the default
level. Results must be
JSON-native (no tuples or objects) and at most 1 MiB. See
[Python API: `record.tool`](python-api.md#extended-event-recording-experimental).
MCP requests other than a tool call (session set-up, tool, resource and prompt lists, resource
and prompt reads), smolagents remote code executors and Ray submissions reach their service
again; the replay names them in a `[LIVE] reached by the re-run` line
([what is and is not intercepted](architecture/replay-modes.md#what-a-mocked-replay-and-a-re-run-reach)).
The result lists the outbound connections the replay made
(`replay_contract.network_connections_live`); they are reported, not blocked. Only
IPv4/IPv6 `connect` calls on Python sockets are listed. Connections that native code opens
itself (`grpcio`; `httpx.AsyncClient` on a `uvloop` loop), Unix sockets (named as a gap) and DNS lookups are not, and a command that is not Python
is not observed itself, so an empty list never shows that nothing reached the network.
On Linux, loading another compiled library that can open connections (`pyarrow`, `duckdb`, a
database driver) makes the coverage `partial` and keeps the verdict from `faithful`, used or
not ([details](architecture/replay-modes.md#unlisted-compiled-libraries); experimental).
On macOS and other systems what a library imports cannot be read, so there any compiled module
outside the standard library and a short list of known ones does the same (`numpy`, `pyarrow`), as does
a library that `ctypes` or `cffi` opens by a path outside the system's directories;
a replay of a pure Python workload can still read `faithful`.
In a strict replay (the default) a listed connection past loopback fails the replay with the
divergence `unserved_network`, since nothing served opens a socket
(`replay_contract.network_connections_unserved`; `--permissive` only counts it;
works today, new in v0.109.0).
Since v0.105.0 (experimental), a recorded call that failed (a rate limit, a 4xx, a 5xx
after the SDK's retries, a timeout) is replayed by raising the same SDK exception class at the same
position, so the workload's error handling runs again.

The replay is **fail-closed** (ADR-0300): an extra model call, a call on an
unsupported surface (`parse`, legacy completions, `with_raw_response`), an MCP or
`record.tool` call with no recorded result (the live tool is not run), a
`record.tool` call whose record cannot be served (`tool_result_not_servable`), or a
recorded response that is never requested makes the replay `failure` with a
`divergence_reason`. A model request with no recorded answer is not sent, also when
it goes around the SDK to a model-API path such as `/v1/chat/completions`, or with a
JSON body that names a model and its input, on any host (experimental;
[which requests, and what is not detected](architecture/replay-modes.md#the-mocked-replay-contract-adr-0300-adr-0304)).
`--permissive` keeps the older warn-and-continue behaviour: it sends such a request,
prints it and only reports — except that an unmatched MCP or `record.tool` call runs live only if
a safety-ladder flag permits its `mutation_class` (the decorator's declared class;
every MCP call counts as `unknown`, so it needs `--allow-unknown-mutation`).
*Changed in v0.105.0 (ADR-0306):* `--permissive` alone used to run every unmatched
MCP call live.

The safety-ladder flags classify the capsule's recorded tool calls for the
`--dry-run` report, and any write-permitting rung (`--allow-mutating`,
`--allow-external-side-effects` or `--allow-unknown-mutation`) adds an audited
`replay_mutating` policy gate before the replay starts; a deny refuses the replay. With `opa` installed the built-in policy always denies, because `nova replay` sends no role: see [the policy gate](cli-reference.md#nova-replay-capsule). Inside the replayed process they gate only the intercepted tool
surfaces (MCP, `record.tool` and, experimental, Google ADK tools through the tool
plugin, and OpenAI Agents and LangChain tools through their `wrap_tools`) — an unmatched call under `--permissive`, and a `replay.yaml`
`allow: true` override — and never stop a tool replay does not intercept:

```bash
# Pass only the rungs you need; the flags can be combined.
nova replay <capsule> --mode mocked --allow-readonly               # read-only tool calls
nova replay <capsule> --mode mocked --allow-mutating               # idempotent / non-idempotent writes (+ policy gate)
nova replay <capsule> --mode mocked --allow-external-side-effects  # external-side-effect tools (+ policy gate)
nova replay <capsule> --mode mocked --allow-unknown-mutation       # unclassified tools (+ policy gate)
```

**Per-tool overrides** (experimental, since v0.105.0, ADR-0306). A capsule's
`replay.yaml` may carry `tool_overrides`; in `mocked` mode they are enforced inside
the replayed process, and `--dry-run` prints the same decisions:

```yaml
tool_overrides:
  - tool_name: send_email
    allow: false   # never run live, even under --permissive
  - tool_name: lookup_order
    allow: true    # re-execute -- only if you also pass the ladder flag for its class
```

`replay.yaml` travels with the capsule, so its restrictions hold and its
permissions need your consent: `allow: true` without the matching `--allow-*` flag
serves the recorded result and reports `override_not_honoured`. An `allow: false`
on a tool recorded on a surface replay cannot intercept (HTTP, shell, an undeclared
function) cannot be enforced: a strict replay refuses to start
(`ToolOverrideUnenforceable`, exit 3), and `--permissive` runs it and reports
`override_unenforceable`. Each override's outcome is listed under
`replay_contract.tool_overrides` in `replay_result.yaml`. An `intervention` replay
intercepts no tool, so there any `allow: false` refuses the start unless `--permissive`.

This is the mode for CI and regression testing: re-run the recorded command
against its recorded responses and diff the result.

**Dry-run** (see what would happen without running):

```bash
nova replay ~/.novafabric/capsules/01HX.../ --dry-run
```

Results land in `$NOVAFABRIC_HOME/replays/<replay-ulid>/replay_result.yaml`. Use
`--output-dir` to change the base directory.

**Mode comparison:**

| Mode | Re-executes command | LLM calls | Tool calls | Output | Primary use |
|---|---|---|---|---|---|
| `forensic` | No | From capsule (read-only) | Not re-executed | Inspection report | Audit / post-incident |
| `semantic` | No | Read-only analysis | Not re-executed | `similarity_score` (0–1.0) | Drift detection |
| `exact` | No | Read-only analysis | Not re-executed | `exact_eligible` + `exact_reasons[]` | Determinism / compliance check |
| `mocked` | Yes (refused for a capsule with no command) | OpenAI Chat Completions / Responses API and Anthropic Messages, sync or async, streamed or not: from the capsule, recorded errors raised again; unsupported surfaces refused | MCP `call_tool`: from the capsule or refused; other MCP requests and other tools **live** ([full list](architecture/replay-modes.md#what-a-mocked-replay-and-a-re-run-reach)) | Replay result + divergence report | CI / regression |
| `intervention` (experimental) | Yes, under mocked semantics | From the capsule, with one substituted event | Other tools **live**; a substituted tool result is not delivered | Replay result + counterfactual capsule | Counterfactual root cause |

**Refusals** (works today). When an OpenAI chat model refuses, the record keeps `content: null`
and `status: success`, and holds the text in `extensions["io.novafabric.refusal"]` as
`[choice index, text]` pairs. Mocked replay serves it back as `message.refusal`; a streamed
refusal is served in one delta. The Responses API records a refusal's text as the message
`content`, so mocked replay serves it as output text, not as a refusal part.

---

### nova diff

Structurally compare two Run Capsules. Aligned field-by-field: model calls
(a span id unique on both sides, then sequence position anchored on identical
requests), tool calls (by tool name + argument hash, then position), environment,
and every file under `outputs/`, nested ones included (by capsule-relative path
and content hash). This is what turns "it worked yesterday, fails
today" into a precise, mechanical answer.

```bash
nova diff ~/.novafabric/capsules/01HX.../ ~/.novafabric/capsules/01HY.../
```

Sample output:

```
Diff: 01HX... → 01HY...
  changed=1  added=0  removed=0
  First divergence: none in model or tool calls

Outputs:
  ~ outputs/stdout.txt
```

**Use as a CI gate.** `--assert-no-regressions` exits 1 if any changes are
detected — a changed, added or removed entry in any section — and, since v0.105.0
(ADR-0303), exits 2 when
the comparison could not be made (a capsule ref that does not resolve, a
`capsule.yaml` or `env.lock` that cannot be read or parsed, or a record line
that could not be read, which is counted in `skipped_malformed_lines` and warned
about on stderr). Since v0.105.0 a model call whose recorded request parameters
(temperature, seed, …) changed also counts as a change (ADR-0303 Amendment 2). Wire it into CI to catch
behavioral regressions before they reach production:

```bash
nova diff cap-a/ cap-b/ --assert-no-regressions
```

**Output formats:**

```bash
nova diff cap-a/ cap-b/ --output-format json               # machine-readable
nova diff cap-a/ cap-b/ --output-format github-annotation  # for PR checks
```

`github-annotation` emits each difference as an `error` line — an added or
removed call included — and a single `notice` when there is none: an `error`
appears exactly when `--assert-no-regressions` would exit 1.

**Asset spec diff.** If both arguments contain `@`, the command falls through
to the asset registry diff (see [nova inspect](#nova-inspect)):

```bash
nova diff my-model@1.0.0 my-model@1.1.0
```

**Group by recorded A/B variant (ADR-0116).** `--group-by variant` labels the
diff as cross-arm or within-arm using each capsule's recorded
`(experiment_id, variant_id)` — read-only, capsule paths only, text/json output
only:

```bash
nova diff --group-by variant runs/arm-a/ runs/arm-b/
```

**Statistical regression gate (experimental, NF-007).** `--significance` runs a
Wald SPRT test over stored boolean-outcome scores instead of a structural diff —
a distinct mode with no positional capsule refs. It reports Wilson confidence
intervals for both sides and exits non-zero on a statistically significant
regression. All candidate outcomes are weighed, so their order in the file does not
change the verdict:

```bash
nova diff --significance --baseline base/ --candidate cand/ --metric task_pass
```

**A common pattern** is capture → replay → diff: capture a baseline; after a code
change, replay it in `mocked` mode (which fails closed if the new code makes a
model or MCP call the recording does not hold), then capture the changed run and
diff that capture against the baseline under `--assert-no-regressions`. A
`mocked` or `intervention` replay also writes a capsule next to its report, so you can
diff that against the original too.

---

## Lineage graph

Replay and diff answer questions about individual runs; lineage answers
questions *across* runs — what a run consumed, what it produced, and what would
be affected if an upstream artifact changed.

Every `nova capture` run automatically writes `lineage.jsonl` into the capsule.
Three edge types are inferred:

| Edge type | Source | Meaning |
|---|---|---|
| `consumed` | `assets.jsonl` entries | The run used this asset |
| `produced_by` | Output files in `capsule.yaml` | This artifact was produced by the run |
| `replayed_from` | Replay metadata | This run is a replay of another |

The edges are also indexed into a local SQLite graph at
`~/.novafabric/registry.db` (same file as the asset registry). **The lineage graph
is a derived index** — if you lose it, run `nova lineage import <runs-dir>`; the
`lineage.jsonl` files inside the capsules are the source of truth. The asset registry
in that file, and the dependency edges declared at asset registration, are not in any
capsule: back them up with `nova backup create`. To copy or replace `registry.db` by hand,
[stop the server first](ops/backup-restore.md#copy-or-replace-the-registry-file).

---

### nova lineage provenance

What did this run (or asset, or artifact) depend on? Walks ancestors.

```bash
nova lineage provenance <run-id>
nova lineage provenance local:my-dataset@1.0.0
nova lineage provenance <run-id> --depth 3
nova lineage provenance <run-id> --output json
```

Options:
- `--depth N` — maximum traversal depth (default: 5)
- `--kind run|asset|artifact` — filter to a specific node kind
- `--output text|json` — output format (default: text)

---

### nova lineage blast-radius

If this asset or artifact changes, which runs would need to be re-evaluated?
Walks descendants — the inverse of provenance.

```bash
nova lineage blast-radius local:datasets/training-set@1.0.0
nova lineage blast-radius <run-id> --depth 2
```

This is the primary "impact analysis" query. Run it before updating a shared
dataset to see what downstream runs depend on it, or during incident response to
scope what a bad artifact touched.

Options: `--depth`, `--kind`, `--output` (same as `provenance`).

---

### nova lineage replay-chain

Show the replay ancestry of a run, back to the original captured run.

```bash
nova lineage replay-chain <replay-run-id>
```

Useful when you have several generations of replays and want to trace which
original capture they all stem from.

Options: `--output text|json`.

---

### nova lineage time-travel

Show the lineage state of a node as of a specific timestamp. Useful for
reconstructing what was known at a point in time, for audits or incident reviews
("what did the dependency graph look like on the day of the incident?").

```bash
nova lineage time-travel <run-id> --asof 2026-05-01T00:00:00Z
nova lineage time-travel local:my-dataset@1.0.0 --asof 2026-04-15T12:00:00Z
```

`--asof` is an ISO-8601 timestamp, compared as an instant: any offset works, and a value without
one is read as UTC. A date alone means midnight UTC at the start of that day.

Options: `--kind`, `--output` (same as `provenance`).

---

### nova lineage import

(Re-)index lineage from capsule directories into the local SQLite graph. Use
this to backfill runs captured before the lineage graph was set up, or to
rebuild the index after moving the database. A capsule is indexed under the
`run_id` of its `capsule.yaml`, so a renamed folder is still the same run.

```bash
nova lineage import ~/.novafabric/capsules/01HX.../    # single capsule
nova lineage import ~/.novafabric/capsules/            # all capsules in the directory
```

A folder that holds capsule records and no `capsule.yaml` is named and not indexed, and the
command exits 1. A capture that still runs is named and does not change the exit code.

The graph is fully derivable from `lineage.jsonl` files in the capsule
directories — losing the SQLite index is not data loss.

> **Scale note.** The SQLite lineage graph is the local-mode default and is
> designed for graphs below roughly 1M edges. A KuzuDB-backed v2 tier for
> larger graphs shipped as **experimental** in v0.10+ (`nova lineage-store
> migrate` / `profile`; see the [lineage migration guide](lineage/migration-guide.md)).
> Postgres (recursive CTE), Apache AGE (openCypher) and JanusGraph (Gremlin)
> backends also ship as **experimental** library classes in
> `novafabric.lineage.backends` (no CLI flag selects them yet). Cross-site lineage
> federation remains **future design** (a protocol prototype lives in
> `novafabric.lineage.federation`; nothing in the CLI or server uses it).

---

### nova lineage emit-openlineage

Emit capsule runs as [OpenLineage](https://openlineage.io) 2.0.2 events
(START / COMPLETE / FAIL). Enables integration with data catalog tools such as
Marquez, Atlan, and OpenMetadata.

```bash
# Print to stdout
nova lineage emit-openlineage ~/.novafabric/capsules/01HX.../ --output -

# Post to an HTTP endpoint
nova lineage emit-openlineage ~/.novafabric/capsules/ --output http://marquez:5000/api/v1/lineage

# Write to a file
nova lineage emit-openlineage ~/.novafabric/capsules/ --output events.jsonl
```

If `--output` is omitted, the target is resolved from `OPENLINEAGE_URL` →
`OPENLINEAGE_FILE` → stdout.

If lines of a capsule's `lineage.jsonl` cannot be read, the command warns on stderr with their
number and sends the rest. See [what the events hold](concepts.md#openlineage-integration).

You can also trigger automatic emission at capture time by setting
`OPENLINEAGE_URL` before running `nova capture` — the orchestrator will post
events without an explicit `emit-openlineage` call. A slow or unreachable endpoint does
not stop the run: each POST has a
[total deadline](concepts.md#openlineage-integration), and a failed one is a warning.

**Custom run facets (experimental, NF-036/037).** Add `--with-facets` to attach
NovaFabric's custom facets to the COMPLETE event — `novafabric_capsule` (capsule/run id
and hash), `novafabric_eval` (verdict + suite + metrics), `novafabric_policy` (promotion
gate decision), and the standard `executionParameters` facet. Add `--otel-correlation`
(implies `--with-facets`) to also attach `novafabric_otel_correlation` (`trace_id` /
`span_id`) so a lineage node links to its OTel GenAI spans: the ids are those of the
`invoke_agent` span that `nova capture --emit-otel-genai` writes for the run. Facets are additive and
schema-validated before emission, so a consumer that ignores them still sees unchanged
core OpenLineage events:

```bash
nova lineage emit-openlineage ~/.novafabric/capsules/01HX.../ --with-facets --otel-correlation
```

> **Note:** these OpenLineage run facets are a different thing from the capsule
> `facets` container (ADR-0196, experimental) — the additive `facets.<domain>`
> evidence objects that record-only modules such as `settlement`, `embodied`, and
> `science` attach to a capsule. Same word, two unrelated places; see
> [Evidence facets](concepts.md#evidence-facets-experimental) in Concepts.

---

### Graph analytics (experimental — ADRs 0212–0215)

Beyond traversal, NovaFabric can turn the whole lineage graph into insight —
all read-only, local-first, and deterministic:

```bash
# Structurally critical nodes: hubs + single points of failure
nova lineage metrics --top 10

# Rank the upstream root-cause suspects for a failed run
nova lineage root-cause 01HX...

# Export the graph for Gephi / yEd / Neo4j
nova lineage export-graph --format cypher -o lineage.cypher

# One synthesized report (hubs, communities, orphans, health, cost)
nova insights --output markdown -o insights.md
```

`metrics` ranks by degree / PageRank / betweenness and flags articulation
points; `root-cause` combines error signals, recency, edge confidence, and
cross-run failure correlation and never fabricates a culprit when there is no
signal; `export-graph` emits byte-stable GraphML/GEXF/Cypher; `insights`
composes all of it plus seeded Louvain communities and best-effort cost, and
reports any unavailable data source as unavailable rather than inventing it.
See the [CLI reference](cli-reference.md#nova-lineage-metrics) for full flags.

### nova lineage consume (experimental)

Runs the JetStream `LineageConsumer` as a foreground daemon: it pulls
NovaFabric lineage events off a NATS subject and bulk-COPYs derived edges into
a KuzuDB graph on a size-or-time flush trigger. This is the cluster-scale
ingestion path alongside the local `nova lineage import` — local-mode capture
never requires it; use it only when events already flow through a NATS
deployment rather than sitting in capsule directories on a shared filesystem.
Requires `pip install 'novafabric[scale,scale-kg]'` (nats-py + kuzu) and a
running NATS JetStream server.

```bash
nova lineage consume --nats-url nats://127.0.0.1:4222 --kuzu-path .nova/kg/lineage.kuzu
```

Options include `--subject` (default `novafabric.lineage.>`), `--batch-size`,
`--fetch-timeout`, `--flush-batch-size`, and `--flush-interval-s` (max seconds
between flushes even below the batch-size threshold). **At-least-once:** a
NATS message is acked only after the flush that writes its edges, and a failed
flush leaves it for redelivery — see the
[CLI reference](cli-reference.md#nova-lineage-consume-experimental-cluster-scale)
for the full flag list and delivery-semantics detail. An event whose `event_id` is
present but not a string, or whose edge endpoint (`run_id`, `parent_run_id` or
`artifact_id`) is missing, empty or not a string, is skipped, logged and counted as
malformed; the rest of its batch is kept. A `RunStarted` event whose
`parent_run_id` is `null` or left out is a root run: it yields no edge and is not
malformed.

## Trust layer

The trust layer is what makes a capsule shareable and auditable: verifiable
redaction of secrets, and a signed Evidence Bundle a reviewer can verify offline
with no NovaFabric runtime. This is the compliance-supporting surface of the
product — it produces evidence that *supports* compliance workflows; it does not
certify or guarantee compliance.

The framework exporters built on it (EU AI Act, ISO/IEC 42001, NIST AI RMF, GDPR, BagIt and
others, all experimental) are listed, with what each produces and which of them refuse a
capsule whose `.seal` fails verification, in
[Standards and specifications](standards-conformance.md).

### nova redact

Re-scan a capsule and update its `redaction-proof.json`. Use this if you want
to re-run the scanner with a different strategy, or if you received a capsule
with potentially unscanned secrets. The rules match credentials (API keys and
tokens), not personal data, and the proof is not signed.

**Re-scan with default strategies** (mask in-place):

```bash
nova redact ~/.novafabric/capsules/01HX.../
```

**Re-scan with strategy overrides** (an unknown rule id exits 2). Choose `mask` (default), `hash`
(SHA-256 first-8 hex chars), or `drop` (remove the field entirely):

```bash
nova redact <capsule> --strategy-override openai-api-key:hash
nova redact <capsule> --strategy-override github-token:drop
```

Capture already replaced what it found, so a re-scan sees only what is left in the files: an
override does not change values that are already masked, and the new proof lists only the
findings of the re-scan.

**Mark a finding as an acknowledged false positive:**

```bash
nova redact <capsule> --mark-unsafe-skip <finding-id> --rationale "test fixture — not a real key"
```

False positives recorded in `unsafe_skips` are preserved across future
re-scans unless you clear them:

```bash
nova redact <capsule> --clear-unsafe-skips
```

The same refusal, with the same `--allow-unsafe-skips`, applies to `nova session export`,
`nova export-rocrate`, `nova export-rocrate-science`, `nova audit bundle` and
`nova export-examiner bagit`: see
[the redaction gate](cli-reference.md#redaction-gate-of-the-capsule-exports). The dashboard cannot
override it: after the refusal it shows the command to run.

A `redaction-proof.json` that the capsule's seal does not cover is not evidence: `nova export-evidence`
and `nova export-blob` refuse the capsule unless you pass `--allow-unsafe-skips`, and
`nova scan-secrets --fail-on` does not exit 0 on it. With the flag, the proof is left out, the
export records LLM02 as `skipped (unsafe)` and attests nothing about the proof. No export carries
a file added after sealing, and a sealed file edited after sealing refuses every export. A capsule
sealed before per-file digests still exports, and the export records `files not individually
covered by the seal (seal predates per-file digests)`. `--strict` refuses any such gap, added
files included, with exit `1` and nothing written.

Capsules with `unsafe_skips` entries block `nova export-evidence` unless you
pass `--allow-unsafe-skips` — so an acknowledged false positive is always a
deliberate, recorded decision, never a silent one.

---

### nova export-evidence

Build a signed **Evidence Bundle** ZIP from a capsule. The bundle is a
self-contained, verifiable archive: a copy of the capsule, its lineage edges, the JSON schemas, Ed25519-signed in-toto DSSE attestations, and a `manifest.json` with a SHA-256 for every file plus the verification recipe
([full list](architecture/sealing-and-verification.md#what-is-in-the-bundle)).
`sha256sum` and an ed25519 verifier check the listed files' digests and the signatures with no
NovaFabric runtime. That alone does not show that no file was added or the manifest edited:
`nova verify bundle.zip` does, and `nova verify` on `run-capsule/` checks the capsule's own seal. This is the primitive
that makes a capsule portable audit evidence you own.

**Generate a signing key** (one time): `nova init` writes an Ed25519 pair to
`$NOVAFABRIC_HOME/keys/signing_key.pem` (private, mode 600) and
`signing_key.pub.pem` (public). Re-running `nova init` keeps an existing pair.

```bash
nova init
```

**Build the bundle:**

```bash
nova export-evidence <capsule> \
  --key ~/.novafabric/keys/signing_key.pem \
  --output evidence.zip
```

**Options:**

- `--key PATH` — PEM-encoded ed25519 private key. Not defaulted: without it the
  command exits 1 and prints the path `nova init` would use.
- `--output PATH` / `-o` (required) — output ZIP path
- `--allow-unsafe-skips` — export even if `redaction-proof.json` contains acknowledged false positives
- `--require-seal` — refuse a capsule with no `.seal` (exit 2). Without it an unsealed capsule still
  exports, and so does one whose `.seal` was deleted unless the NovaSeal log records its run
  ([a removed seal](architecture/sealing-and-verification.md#a-removed-seal)); that one, and a seal
  that fails verification, is always refused
- `--include-derived` — carry `c2pa-manifest.json`, `aibom.json` and `system-card.intoto.json`
  (if present, added after sealing) under `derived/` in the bundle. They are listed as not
  covered by the seal. Off by default; any other added file is still left out. With the flag,
  each of the three that ships is secret-scanned, also one that stays in `run-capsule/`
  (an unsealed capsule, a seal made before per-file digests, or a file the seal covers). A
  finding, or a file that is not UTF-8 JSON, refuses the export (exit 1). The rules for keys
  known only by length and alphabet do not read two random values: a DSSE envelope's
  `signatures[].sig` in the form of an ed25519 signature, and the `content` of a SHA-256 hash
  object in a CycloneDX document's `components[].hashes[]`.
  Carrying applies to `nova export-evidence` for a single capsule only; no other export
  (capsule sets, the dashboard, the server) carries these files. `nova verify` in 0.107.0 and
  0.114.0 passes a carrying bundle without any note that it holds files the seal does not cover.
- `--timestamp` / `--timestamp-url URL` / `--timestamp-optional` — opt-in RFC 3161
  timestamp of the bundle (off by default; see `nova export-evidence --help`)
- `--sigstore` — publish the run attestation's DSSE envelope to a Rekor transparency
  log (see the note below)

**Bundle layout:**

```
evidence.zip
├── manifest.json                       # index + manifest_hash
├── run-capsule/                        # byte-identical capsule copy
├── lineage-subgraph/edges.jsonl        # lineage for this run
├── attestations/                       # in-toto Statement v1, DSSE-enveloped
│   ├── run.intoto.json
│   ├── redaction.intoto.json
│   ├── lineage.intoto.json
│   └── bundle.intoto.json
├── signatures/                         # raw signature + public key per envelope
│   ├── *.sig
│   └── *.cert
├── schemas/                            # all JSON schemas vendored
└── README.md                           # human-readable verification recipe
```

> **Note.** `--sigstore` is Rekor *publication*, not keyless signing: when
> `NOVA_REKOR_URL` is set it uploads the run attestation's DSSE envelope to that
> Rekor log and prints the entry id; when it is unset it prints a warning and the
> export still exits 0. The bundle is always signed by `--key`. Sigstore keyless
> signing of the bundle is **planned**; capsule seals have it today (`nova seal sign --backend sigstore`, experimental).

---

### Cryptographic sealing (experimental)

> **Status: experimental — shipped in v0.10+, interfaces may change before the
> v1.0 schema freeze.**
>
> The **NovaSeal** in-process signing core is implemented and tested: DSSE
> signing (ECDSA P-256), an **opt-in**
> [RFC 3161](https://www.rfc-editor.org/rfc/rfc3161) trusted timestamp (since v0.103,
> ADR-0292: with no `tsa_url` in `novaseal.yaml` no timestamp is requested and no network
> call is made — earlier releases silently defaulted to FreeTSA), and an
> append-only SQLite Merkle log, verified by `nova verify <capsule>` — which
> reports `signature_ok`, `timestamp_ok`, and `log_integrity_ok`. Verification is
> self-contained: new seals carry their Merkle inclusion proof, so an auditor needs only the
> capsule — no `novaseal.yaml` and no copy of your log; a check that cannot run prints
> `NOT CHECKED` / `NOT PRESENT` and does not fail the command. Sealing is
> opt-in via `$NOVAFABRIC_HOME/novaseal.yaml` (`~/.novafabric/novaseal.yaml` by default); maker-checker seal flows are
> `nova seal propose / approve / verify` (ADR-0059). See the
> [NovaSeal configuration guide](novaseal-configuration.md) and the
> [CLI reference](cli-reference.md#nova-verify-capsule).

**Still planned** (ADR-0041 design intent, not shipped): the dedicated,
network-hardened NovaSeal signing *service*, qualified timestamps,
Sigstore-keyless signing as the default path, and WORM-backed retention at the
seal layer. For the most stable portable proof today, use the
[Evidence Bundle](#nova-export-evidence) above — ed25519-signed bundles with
in-toto DSSE attestations and verifiable redaction proofs, verifiable offline.

---

## Non-Python client capture

For agents that do not run in Python — Claude Code, Cursor, Continue.dev,
Node.js, Go, Rust — NovaFabric provides two transparent proxy commands that
capture LLM API calls without modifying the client. Both write into the same
capsule schemas as the in-process hooks.

### nova mcp-proxy (experimental)

A transparent proxy that sits between an MCP client and an upstream MCP server,
recording every `tools/call` request/response pair into a capsule.

Two transport modes are supported.

**Stdio mode (default):** wraps the upstream MCP server process.

```bash
export NOVAFABRIC_CAPSULE_DIR=/path/to/.novafabric/runs   # a fresh capsule is created under it
nova mcp-proxy -- npx -y @modelcontextprotocol/server-filesystem /tmp
```

Or name the capsule directory itself:

```bash
nova mcp-proxy \
  --capsule-dir .novafabric/runs/01HX.../ \
  -- /usr/local/bin/my-mcp-server --flag
```

If `--capsule-dir` is omitted and `NOVAFABRIC_CAPSULE_DIR` is not set, a fresh
capsule directory is allocated automatically under `.novafabric/runs/`.

**Claude Desktop integration.** Replace the upstream server entry in
`claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "filesystem": {
      "command": "nova",
      "args": [
        "mcp-proxy",
        "--capsule-dir", "/Users/me/.novafabric/runs/01HX...",
        "--",
        "npx", "-y", "@modelcontextprotocol/server-filesystem", "/tmp"
      ]
    }
  }
}
```

**HTTP mode (v0.6.3):** listens on a TCP port and forwards POST/SSE to an
upstream HTTP MCP server. An SSE answer is relayed to the client as it arrives
(progress notifications included); a JSON answer is sent whole. Each upstream read
has an idle limit of one hour (`--upstream-timeout` sets it); connecting gives up
after at most 5 s per address. On Linux, a client that hangs up during an SSE reply
ends that upstream request; a silent non-streaming call is still held until the limit. Only POST is
proxied: a GET for a server-initiated stream, or a DELETE ending a session, gets
`501`.

```bash
nova mcp-proxy \
  --listen 127.0.0.1:8765 \
  --upstream-url http://upstream-mcp.internal:9000/mcp
```

Stdio and HTTP modes are mutually exclusive per invocation. One proxy
invocation handles one upstream server.

Records use the same `tool-calls.jsonl` schema as the SDK hook, plus an
extension field `extensions["io.novafabric.capture_method"] = "proxy"`.

Unless the proxy records into the capsule of an enclosing `nova capture` (which scans
it when it finishes), each record is secret-scanned and redacted before it is
appended. There is no `redaction-proof.json` for such a capsule, and the scan has the
[limits of the rule pack](architecture/run-capsule.md#what-the-scanner-detects-and-what-it-does-not).

**Status: experimental.** The API may change.

**HTTP mode refuses browser pages (works today), in `nova api-proxy` too.** A request is forwarded only if its
`Host` is a loopback name, the `--listen` host, a name given with `--allowed-host`, or —
on a network bind such as `0.0.0.0` — an IPv4 address; and if it has no `Origin` header
or one naming that same host and port (or an `--allowed-host`); and if it has no
`Sec-Fetch-Site` header or one saying `same-origin` or `none`, which also stops a page on
another port or subdomain. Anything else gets 403. MCP and LLM API clients send neither
header. A browser adds `Sec-Fetch-Site` only for `https`, `localhost` and loopback
addresses, so on a plain-HTTP network bind a cross-site `GET` without `Origin` is still
forwarded. A client that reaches the proxy by another name (a
container or service name) needs `--allowed-host NAME`. There is no client
authentication: anyone who can open a connection to the listener can use it, so keep it
on `127.0.0.1` unless the network is trusted.

---

### nova api-proxy (experimental)

A transparent HTTP proxy for non-Python LLM clients. The client points its
`*_BASE_URL` environment variable at the proxy; the proxy forwards to the
upstream LLM API and records every call into `model-calls.jsonl`. Token-count
requests (`/v1/messages/count_tokens`, `/v1/responses/input_tokens`) are
forwarded but not recorded, because they are not model calls. Outside `nova capture`,
each record is secret-scanned and redacted before it is appended, as for
`nova mcp-proxy` above. Credentials in `--upstream-url` (`user:password@`) are sent
upstream as Basic auth and are not printed or recorded.

Inside `nova capture` the proxy records into the active capsule. Its answers then carry one extra
header, `x-novafabric-proxy-account`, which tells the capture hooks of a Python client that the proxy
has taken the call over, so that it is not counted as a missing model call too. The value is good for
that one answer: an answer that a gateway in front of the proxy sends again leaves the call counted.
So does a redirect from the proxy to a server that nothing records, and a retry of a request that
something other than the proxy answered first. A call that the proxy
cannot record, or that is under way when the proxy is killed, is counted as missing. So is one whose
client gave up before the answer, even when the proxy recorded it.

```bash
# Terminal 1: start the proxy
nova api-proxy \
  --upstream-url https://api.openai.com \
  --listen 127.0.0.1:8765

# Terminal 2: point your LLM client at the proxy. The path is forwarded as it is, and
# OpenAI clients expect the /v1 in the base URL.
export OPENAI_BASE_URL=http://127.0.0.1:8765/v1
node my_agent.js     # any client that reads OPENAI_BASE_URL
```

For Anthropic, whose clients add `/v1` themselves:

```bash
nova api-proxy \
  --upstream-url https://api.anthropic.com \
  --listen 127.0.0.1:8765

# in a second terminal
export ANTHROPIC_BASE_URL=http://127.0.0.1:8765
claude               # Claude Code
```

**Options:**

| Flag | Default | Description |
|---|---|---|
| `--upstream-url` | (required) | The LLM API base URL to forward to |
| `--listen` | `127.0.0.1:8765` | Proxy listener address as `host:port` |
| `--capsule-dir` | auto-allocated | Where to write `model-calls.jsonl`; falls back to `NOVAFABRIC_CAPSULE_DIR` |
| `--upstream-timeout` | `60.0` | Timeout per upstream read, in seconds (httpx applies it to each read, not to the whole call). Connecting has its own, shorter limit: 5 s per upstream address, or this value if it is lower |

**Streams are relayed as they arrive.** A request that asks for a stream
(`"stream": true` in its JSON body, or `alt=sse` in its query, as Gemini uses)
gets the upstream's `text/event-stream` answer piece by piece, so the client sees
tokens as the model produces them. An HTTP/1.1 client receives it with chunked
transfer encoding, so a stream the upstream cuts short arrives visibly
incomplete. Every other answer, including a JSON error to a stream request, is
sent whole once it has arrived. Either way the upstream status and headers are
relayed (including `retry-after`, `x-should-retry`, `x-ratelimit-*` and
`request-id`, so client SDK retries see them).

For the record, an SSE stream is merged into a synthesized non-streaming
envelope, written when the stream ends. Replies of the OpenAI Chat Completions,
OpenAI Responses (`/v1/responses`) and Anthropic Messages APIs are read into the
reply text, tool calls, finish reason and token counts. For a Responses call, the
request's `input` and `instructions` are not yet recorded. A stream that did not run to its end
(the upstream failed part-way, or the client hung up, which closes the upstream
stream) keeps what reached the client, without an unfinished last word that could start a
secret, and is flagged `extensions."io.novafabric.stream_complete": false`. A stream that delivers an `error`
event is recorded with `status: error`.

**Stopping the proxy.** SIGINT, SIGTERM and SIGHUP record the calls still open, a call without
an answer as `NoResponse`. The exit code is 128 plus the signal number, so 143 after SIGTERM; in a
systemd unit of your own, set `SuccessExitStatus=143`.

The proxy sends every call through one HTTP client, so upstream connections are
reused; it stores no cookies. On a host whose IPv6 route silently drops packets,
a new connection still waits up to 5 s on the IPv6 address before it tries IPv4.

The proxy is base-URL override only. No TLS MITM, no local CA.

**Status: experimental.** ADR-0026.

---

## Asset registry

The Asset Registry is NovaFabric's identity layer: a local SQLite database at
`~/.novafabric/registry.db` (override: `NOVAFABRIC_DB_PATH`) that tracks AI
assets — models, agents, prompts, tools, datasets, evaluation suites, and
deployment endpoints — with lifecycle statuses and promotion history. Each asset
is addressed as `name@version` and pinned to a git SHA at registration.

> **Promotion is governance metadata only.** Promoting an asset updates one DB
> record. It does **not** restart, deploy, or redeploy anything — it records a
> lifecycle decision, and (for agents) gates on a passing eval.

### nova register

Register an asset from a YAML spec file.

```bash
nova register my-model.yaml
nova register research-agent.yaml
```

**Model spec example:**

```yaml
novafabric_spec_version: "1"
asset_type: model
name: fraud-detection-model
version: 1.2.0
status: development
description: "XGBoost fraud detection model trained on transactions dataset"
spec:
  framework: xgboost
  artifact_path: s3://ml-artifacts/fraud-detection/v1.2.0
```

**Agent spec example:**

```yaml
novafabric_spec_version: "1"
asset_type: agent
name: support-triage-agent
version: v1.0.0
status: development
description: "LLM agent that triages incoming support tickets"
spec:
  model:
    provider: anthropic
    name: claude-haiku-4-5-20251001
    temperature: 0.1
  tools:
    - search_knowledge_base
    - create_ticket
  prompts:
    system: "You are a support triage assistant. Classify incoming tickets by priority."
  policies: []
  evals:
    - triage_accuracy_suite
```

Spec files are validated strictly: a key NovaFabric does not define — at the top level or
inside `spec:` — is a validation error that names the key, so a typo such as `suite_name:`
for `suite:` is caught instead of silently dropped. Put vendor or custom data under the
optional top-level `extensions:` mapping (reverse-DNS keys, kept verbatim), or in `tags:` /
`external_refs:` (string values). (Before this change, unknown keys were accepted and
discarded.) A NaN or infinity (`.nan`, `.inf`) in `extensions:`, in an agent's
`prompts` / `policies` / `memory`, or as `model.temperature` is a validation error: JSON
cannot hold one, and it would have been stored as `null`.

```yaml
extensions:
  com.example.owner: fraud-team
  com.example.cost-centre: {id: 4711}
```

Supported asset types and their `spec` fields (`src/novafabric/spec/models.py`):

| `asset_type` | Required `spec` fields | Optional `spec` fields |
|---|---|---|
| `model` | `framework`, `artifact_path` | — |
| `agent` | `model` (`provider`, `name`), `tools`, `prompts`, `policies` (may be `[]`), `evals` (at least one) | `memory`, `model.temperature` |
| `prompt` | — (`spec:` itself is optional) | `template` |
| `tool` | — (`spec:` itself is optional) | `entrypoint` |
| `dataset` | — (`spec:` itself is optional) | `path` |
| `evaluation` | — (`spec:` itself is optional) | `suite` |
| `deployment` | — (`spec:` itself is optional) | `endpoint` |

Exits 0 on success, 1 on validation error or duplicate. Use `nova validate
<spec.yaml>` to validate without registering.

---

### nova suggest-register

Analyze captured Run Capsules and suggest assets to register. This inverts the
onboarding workflow: capture first, then let NovaFabric propose what to register
from observed evidence (models seen, tools called, agent command).

```bash
# Interactive: scan 10 most recent capsules, prompt per suggestion
nova suggest-register

# Write draft YAML files without registering
nova suggest-register --draft-only --output-dir ./drafts/

# Auto-register high-confidence suggestions (models + tools, skip agents)
nova suggest-register --auto --min-confidence 0.8 --skip-types agent

# Analyze a specific run by ID
nova suggest-register 01HXAY7M5JZ8R7K4P9DPBYK2WX
```

**Confidence levels:** models = 100% (every observed call), tools = 80% (min 2 calls,
added up over the scanned capsules),
agents = 70%. Post-capture, a one-line hint is printed when unregistered assets are
detected. Disable with `NOVAFABRIC_SUGGEST=0`.

---

### nova list

List registered assets. Filter by type or lifecycle status. Use `--stale` to surface
assets with no promotion, consumption, or eval activity in the last N days.

```bash
nova list
nova list --type agent
nova list --type model --status staging
nova list --status production

# Stale asset detection
nova list --stale                          # assets inactive > 30 days
nova list --stale --stale-days 60          # custom threshold
nova list --stale --status production      # stale production assets only
```

`--stale` output adds `last_activity_at` and `days_stale` columns. Activity includes
any promotion, capsule consumption (`assets.jsonl`), or eval run.

---

### nova inspect

Show full metadata for an asset. If version is omitted, shows the latest.

```bash
nova inspect fraud-detection-model@1.2.0
nova inspect support-triage-agent          # latest version
```

Output includes the full spec YAML, lifecycle status, git commit at
registration, and eval results for agent assets.

---

### nova promote

`nova promote` is a sub-group with four commands (`direct`, `keygen`, `propose`, `approve`). Valid lifecycle transitions:

```
development → staging → production → archived
```

Direct transitions (e.g. `development → production`) are permitted. Once
`archived`, no further promotion is possible.

#### nova promote direct

Single-actor promotion (original behaviour):

```bash
nova promote direct fraud-detection-model@1.2.0 --to staging
nova promote direct fraud-detection-model@1.2.0 --to archived
```

**Protected stages (ADR-0312).** `production` is protected. `nova promote direct --to
production` is refused unless an OPA policy explicitly allows the `promote_direct`
action, and the shipped default policy denies it. With no OPA installed there is no
explicit allow, so it is refused. `--force` does not bypass this. Use `propose` +
`approve` below, or see the CLI reference for loading an allow policy. The dashboard's
Promote button and the HTTP promote endpoints go through the same gate and answer 403.

**Eval gate.** Agent assets require a passing `nova eval` result before
promotion to `staging` or `production`. Use `--force` to override
(requires interactive confirmation; recorded as forced in the audit trail):

```bash
nova promote direct support-triage-agent@v1.0.0 --to staging --force
```

**SLSA provenance on promotion (experimental).** Add `--slsa-provenance` to emit a
DSSE-signed `slsa.dev/provenance/v1` attestation for the promotion, and
`--slsa-ml-profile` to emit the **SLSA-for-ML** profile instead — its `buildDefinition`
captures dataset versions/hashes and seeds, and its byproducts bind the promoted model to
the digest of its recorded eval results (omitted when none is recorded) (NF-057). Both verify with `nova verify-envelope` or stock
`cosign`:

```bash
nova promote direct my-model@1.0.0 --to staging \
    --slsa-provenance --slsa-ml-profile --slsa-out my-model.slsa.json
```

#### nova promote propose + nova promote approve

Maker-checker two-step flow for regulated deployments (ADR-0058, verified since
ADR-0312). Two different people, each with their own Ed25519 key, and each key bound
to that person by an operator-held **signer trust list**.

**One-time setup.**

```bash
# Each signer creates a key; this prints the trust-list entry for it.
nova promote keygen --identity alice
nova promote keygen --identity bob
```

An operator copies the printed entries into the trust list. It is read from
`NOVAFABRIC_PROMOTE_SIGNERS` if set, otherwise `$NOVAFABRIC_HOME/promote-signers.yaml`.
Each entry should keep only the roles that person holds:

```yaml
signers:
  - identity: alice
    public_key: <from keygen>
    roles: [proposer]
  - identity: bob
    public_key: <from keygen>
    roles: [approver]
```

**Each promotion.**

```bash
# Step 1 — maker proposes (signature verified before the proposal is stored)
nova promote propose fraud-detection-model@1.2.0 --to production --identity alice

# Step 2 — checker approves (both signatures verified, then the asset is promoted)
nova promote approve fraud-detection-model@1.2.0 --identity bob
```

What is enforced today:

- `--identity` is **required** on both commands. It must name a key that already exists.
  Neither command ever creates a key.
- Each signature is verified with the public key the trust list binds to the claimed
  identity. An unlisted key, a key bound to another name, a missing role, or a
  signature that does not verify is refused: exit `3` on the proposal side, `4` on the
  approval side.
- The approval is bound to one proposal: its id, target stage and the maker's signature.
  Editing the stored proposal makes approval fail.
- Separation of duties compares the bound identities and keys, so one person cannot
  approve their own proposal under a second name. Self-approval exits `6`.
- Proposals stored before ADR-0312 still list, as `unverified`. They cannot be approved.
  A new `propose` supersedes them.

**Every single-actor route into production is gated the same way.** `nova promote direct`,
`nova prompt promote`, the dashboard and `nova serve` promote endpoints, the `nova server`
route `PUT /v0/assets/{id}/promote` (403 `promote_direct_denied`), and a `nova rollback` to a
version that was never in production all need an explicit `promote_direct` policy allow;
`--force` does not bypass it. `PUT /v0/assets/{id}/promote` records the authenticated principal
(`server:<subject>`) as `promoted_by`, as registration does; a request-body `actor` is ignored.
Its `force` field must be a JSON boolean: any other value (the string `"false"` included) is a
400.

**Limit.** The trust list is the trust anchor. Anyone who can edit it — or who can set
`NOVAFABRIC_PROMOTE_SIGNERS` / `NOVAFABRIC_HOME` for the process doing the approving — can bind
a second key to a second name. Keep it owned by an operator and read-only to signers, and do
not let signers choose the environment of the process that verifies them (ADR-0312 Limits).

---

### nova rollback

Roll back an asset to its most recent previous production version in one command.
Atomically archives the current production version and restores the previous one.
Designed for incident response — no manual registry queries needed.

```bash
nova rollback my-agent --actor on-call-eng
nova rollback my-agent --to v1.8.0 --actor on-call-eng   # explicit target
nova rollback support --type model                       # the name has several types
```

A rollback changes one asset type only: the type of the `--to` version, else the only type with a
version of that name in production. With more than one, it writes nothing and asks for `--type`
(works today).

Steps performed in a single DB transaction:
1. Find the current `production` version (error if none).
2. Find the most recent prior `production` version (auto, or use `--to`).
   Without `--to`, a version an earlier rollback withdrew is skipped, so a second rollback goes
   further back and does not restore the version you just withdrew. `--to` still restores it,
   and the version that rollback had put in its place can still be chosen later (works today).
   A version an operator archived while it was in production is skipped too, until `--to` restores
   it. If nothing is left to choose, or the history does not say whether a version was
   withdrawn, the command writes nothing, exits 1 and prints the `nova rollback … --to` command
   for each version that can be named, with a note on those an operator archived. The dashboard's
   rollback dialog offers the same list.
3. Archive the current production version.
4. Promote the prior version back to `production`.
5. Write an audit log entry with a `rollback_reason` and a `gate` field.

"Prior production version" comes from the registry's append-only status history. A version
that was in production before is restored without a policy decision, even if it is archived — that is what
incident response needs. A `--to` target that was **never** in production is refused unless
the `promote_direct` policy action explicitly allows it (ADR-0312), the same gate as
`nova promote direct`; otherwise `promote --to staging` followed by a rollback would be a
single-person path into production. `--actor` is recorded in the audit trail.

---

### nova capture — asset status gate

Before spawning the subprocess, `nova capture` can verify that a named asset is in
the required lifecycle status. Nothing is written to disk if the check fails.

```bash
# Hard block — exits non-zero if my-agent@v1 is not in staging or production
nova capture --asset my-agent@v1 --require-asset-status staging,production -- python agent.py

# Soft warn — logs a warning but does not block
nova capture --asset my-agent@v1 --warn-if-asset-status development -- python agent.py

# Block if the asset is not registered at all (default: warn only)
nova capture --asset my-agent@v1 --require-asset-status production --require-registered -- python agent.py
```

This is an opt-in gate. Without `--asset`, capture behaviour is unchanged.

---

### nova eval

Run evaluation suites declared in an agent's spec and store the results in
the registry. Suites are resolved via the `novafabric.evals` Python entry-point
group.

```bash
nova eval agent support-triage-agent@v1.0.0
```

A suite that no installed package registers fails the eval (exit 1). `triage_accuracy_suite` in
the example spec is such a name: replace it with a suite you have.

After a passing eval, `nova promote direct <name@version> --to staging` will succeed without
`--force`. `production` is a protected stage: reach it with `nova promote propose` +
`nova promote approve`, unless a policy explicitly allows `promote_direct` (ADR-0312).

The bundled **standard eval suites** (GAIA, SWE-bench, AgentBench, MMLU, Smoke)
run in OCI-pinned containers, and promotion can be Rego-gated to block on a
regression against a recorded baseline.

**Guard against benchmark contamination (experimental, NF-028).** Contamination
silently inflates scores, so NovaFabric records the dataset + split content hashes an
eval ran against. Check a capsule against a configurable registry of known-bad hashes:

```bash
nova eval contamination-check ./my-capsule --registry known-bad.json --json
```

It reports a status per dataset (`current` / `superseded` / `contaminated` / `unknown`)
and **exits `4`** when any dataset is contaminated or superseded, so CI can gate on it.
It fails closed: a facet it cannot read or validate is reported as `invalid`, with a
reason, and also exits `4`.
Detection only — no remediation. See the [feature tour](tutorials/feature-tour.md#17-prove-supply-chain-provenance--eval-integrity)
for the dataset provenance and SLSA-for-ML surfaces that pair with it.

---

### nova report

Generate an asset inventory report. Defaults to Markdown on stdout.

```bash
nova report                        # Markdown to stdout
nova report --format json          # JSON to stdout
nova report --output report.md     # write to file
nova report --format html --output inventory.html   # self-contained HTML + by-type chart (ADR-0201)
nova report --format pdf --output inventory.pdf      # requires the optional WeasyPrint extra
```

`--format pdf` requires `--output` and the optional `pip install 'novafabric[compliance]'`
extra (WeasyPrint); without it the command exits 1 with an install hint.

Sample Markdown output:

```markdown
# NovaFabric Asset Inventory

## Agents

| Name | Version | Status | Created At |
| ---- | ------- | ------ | ---------- |
| `support-triage-agent` | `v1.0.0` | development | 2026-12-24T03:41:19 |

## Models

| Name | Version | Status | Created At |
| ---- | ------- | ------ | ---------- |
| `fraud-detection-model` | `1.2.0` | staging | 2026-12-24T03:41:13 |
```

---

## Local dashboard

### nova serve (experimental)

An opt-in local HTTP dashboard for browsing capsules, registry assets, and the
lineage graph. **The CLI remains the canonical interface**; the dashboard is a
read-oriented satellite. Every dashboard mutation displays the equivalent `nova`
command and is logged to `~/.novafabric/dashboard-audit.jsonl`, so nothing the
dashboard does is invisible to the CLI-first audit trail.

**Install the optional extra** (one time):

```bash
pip install 'novafabric[serve]'
```

This adds FastAPI and uvicorn, and the DuckDB, PyArrow and python-louvain libraries the
dashboard uses.

**Start the server:**

```bash
nova serve --experimental
```

The `--experimental` flag is mandatory and acknowledges that the dashboard
API may change.

The terminal prints a link with a single-use ticket:

```
Dashboard: http://127.0.0.1:4321/dashboard?ticket=<ticket>
API docs:  http://127.0.0.1:4321/api/docs
```

The API docs link carries no token: `/api/docs` (a page without script that links to the
OpenAPI document) is public, and so is `/api/openapi.json` on a local server (a shared server
asks for the token), while the routes they describe still need one.

Click the link to open the dashboard in your browser. It works once, within 10
minutes; the dashboard exchanges it for a session cookie, good for up to 8 hours,
until 30 minutes pass without a request, or until the browser closes (a reload or a second tab keeps working). For another link, run `nova serve --new-link` (add
`--scope read` or `--scope operate` for a link with less than admin rights, and
`--topology` for the topology view) with the same `NOVAFABRIC_HOME`; or, later or in another
browser, open `/dashboard` and paste the session token into the connect form. The token is
written to `$NOVAFABRIC_HOME/.serve-token` (mode 0600) — the start-up panel
prints the resolved path, which is `~/.novafabric/.serve-token` only when
`NOVAFABRIC_HOME` is unset.

`nova serve --end-sessions` signs every browser out without restarting the
server, and closes the live streams their pages have open within 15 seconds. The
server token and the tokens you issued stay valid, and a stream that a script opened
with one of them stays open.

The token is **not** rotated on every restart. `nova serve` reuses an existing
`.serve-token` file, so a token you pasted earlier keeps working after a
restart (a link and its cookie session do not) — and the token
stays readable on disk (mode 0600) after the server exits. Delete the file if
you want the next start to mint a fresh token.

**Flags:**

| Flag | Default | Description |
|---|---|---|
| `--experimental` | (required) | Acknowledges the experimental gate |
| `--port` | `4321` | TCP port |
| `--host` | `127.0.0.1` | Bind address; localhost only without `--insecure` |
| `--capsule-dir` | `$NOVAFABRIC_CAPSULE_DIR`, else `$NOVAFABRIC_HOME/capsules` | Where to look for capsules (where `nova capture` writes) |
| `--db-path` | `$NOVAFABRIC_DB_PATH`, else `$NOVAFABRIC_HOME/registry.db` | Registry/lineage SQLite path |
| `--no-browser` | off | Do not auto-open a browser tab |

**Capsule index.** `nova serve` keeps a `runs_cache` SQLite index so the Runs
tab stays fast regardless of how many capsule directories are on disk. The index
is built on startup and refreshed every 2 s by `CapsuleWatcher`. If capsules
were added while the server was stopped, force a full re-index:

```bash
nova ingest-capsule --all                       # re-index everything
nova ingest-capsule <run_id>                    # index a single capsule
nova ingest-capsule --watch                     # foreground watcher loop
```

Two watcher backends: `WatchdogBackend` (`pip install 'novafabric[watch]'`; uses
inotify/FSEvents) and `PollingBackend` (zero extra deps). The default, `auto`, uses
watchdog when it is installed and falls back to polling otherwise. Force one with
`NOVA_WATCHER_BACKEND=polling|watchdog` and set the poll period with
`NOVA_WATCHER_INTERVAL=<seconds>` (default 2); an unknown value is refused at start-up.

**Navigating.** The 30 tabs are grouped in the sidebar under seven headings:
Overview · Runs & Debug · Govern & Promote · Provenance & Trust · Compliance ·
Platform · Reports & Export. Since v0.98.3 the groups **start collapsed**, each
showing its tab count — click a heading to expand it. The group holding the
tab you are on is always expanded, so your current location is never hidden,
and whatever you expand or collapse is remembered in that browser. Every tab is
deep-linkable as `?tab=<id>`, and the
Compliance tab is itself a hub whose five panel groups (Frameworks · Audits ·
Privacy · Exports · Assurance) are deep-linkable as `?sub=<group>`. Navigation
shortcuts are mnemonic two-key sequences — press `g` then the tab's letter
(`g h` Home, `g r` Runs, `g c` Compliance); press `?` for the full map, and
`⌘K` / `Ctrl-K` for the command palette. (v0.97.0 replaced the earlier
positional `1`–`9` keys with these sequences; tab ids and `?tab=` links are
unchanged.)

**What the dashboard covers:**

- **Runs tab** — list, search, and filter capsules; status filter pill-bar; hover copy-run-ID; inspect file tree; validate schema; view secret scan results; replay (forensic / dry-run); redact; export evidence. Multi-select up to 5 for N-run diff.
- **Registry tab** — list and inspect registered assets; register; run evals; promote (`direct` sub-command); bulk-promote checkbox; compare two spec versions (diff table); eval trend sparkline.
- **Evidence tab** — list signed bundles; in-browser ed25519 verify; full server-side cryptographic verify of the bundle.
- **Holds tab** — place and release legal holds on registries; view all active holds with duration and reason; sidebar count badge.
- **Lineage tab** — interactive DAG rendered with React Flow; provenance, blast-radius, and replay-chain highlight modes; ancestry breadcrumb; click or double-click a node to select it.
- **Diff tab** — structural diff; 2-run or N-run (up to 5) comparison; an aligned table (3–5 runs, with each run's first divergence) and stacked collapsible cards in N-run mode; URL-persistent `?run_ids=a,b,c` for sharing.
- **Audit tab** — unified mutation audit log (every dashboard write action with equivalent `nova` command); action-type filter.
- **Policy tab** — interactive OPA/Rego policy tester; ALLOW/DENY badge (`NOT EVALUATED`, treated as a denial, when nothing was evaluated); explain toggle for full OPA trace output. Checking the packaged policies needs a `read` token; submitting your own Rego needs `admin`, and `opa` always runs sandboxed (no server environment, no `opa.runtime`/`http.send`/`net.lookup_ip_addr`).
- **Commands tab** — live command builders across journey tracks with copy buttons.
- **Home tab** — staleness indicator (amber border on resume cards > 24 h).
- **Capture tab** — recent capsules panel with "Open folder" links for local paths.
- **Runs filter bar and saved views** *(experimental)* — `status:error -model:gpt-4o` filters are
  `nova query --where` predicates, with a node / root / tree scope; "save current as" writes a
  `nova view` file that `nova view run` can re-run. Honest aggregates say "no value" and
  refuse rather than show `$0.00` for an unpriced model. See
  [dashboard.md](dashboard.md#filter-bar-experimental--adr-0232-d1d3-adr-0233).
- **Evidence cart** *(experimental, `admin` scope)* — collect runs, then export them as one signed
  Evidence Bundle. See [dashboard.md](dashboard.md#evidence-cart-experimental--adr-0239).
- **Dashboards tab** *(experimental, `g 4`)* — render, validate and save ADR-0235 widget and
  dashboard JSON files (the same files `nova dashboard` manages). See
  [dashboard.md](dashboard.md#dashboards-view-experimental--adr-0235--adr-0236).

> The dashboard also surfaces a component-status view covering the
> cluster-scale subsystems (NovaSeal, collector, object store, metadata DB,
> parent/child capsules). These shipped in v0.10+ as **experimental /
> prototype** tiers — implemented and tested, but not validated at target
> scale. Check each component's maturity label in [ROADMAP.md](../ROADMAP.md)
> rather than treating presence in the status view as production readiness.

**What requires the CLI.** Some operations are intentionally CLI-only:
`nova report`, lineage time-travel, OpenLineage emission, `nova mcp-proxy`,
`nova api-proxy`, cluster runners, mocked replay, semantic/exact replay,
`nova promote propose/approve` (maker-checker). See
[docs/dashboard.md](dashboard.md) for the full capability matrix.

**Security model:**
- Localhost only by default (binds `127.0.0.1`)
- Session token required on every `/api/*` request as an `Authorization: Bearer <token>`
  header (`?token=` is refused; live streams take a ticket), or the
  session cookie and page key the dashboard link is exchanged for
- DNS-rebinding defence (`Host` header validated)
- No cross-origin access; a development dashboard on another loopback port is
  [opted in](api-reference.md#cross-origin-dashboards-development-cors) with `NOVAFABRIC_SERVE_DEV_CORS=1`
- Every write action is confirm-gated and audit-logged

Stop the server with `Ctrl+C`. The session token is kept: a server started again with the
same `NOVAFABRIC_HOME` accepts it.

**Status: experimental.** The dashboard API (endpoint shapes, field names)
may change between minor versions.

---

## Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `NOVAFABRIC_HOME` | `~/.novafabric` | Root directory for all internal NovaFabric data. Set this once to redirect all files (registry.db, .serve-token, dashboard audit log) to a shared location. |
| `NOVAFABRIC_DB_PATH` | `$NOVAFABRIC_HOME/registry.db` | SQLite path for asset registry and lineage graph. Overrides `NOVAFABRIC_HOME` for this path only. |
| `NOVAFABRIC_METADATA_DB_PATH` | `$NOVAFABRIC_HOME/metadata.db` | SQLite path for the MetadataStore (runtime and `nova db upgrade`). `NOVAFABRIC_DB_PATH` does not select it. |
| `NOVAFABRIC_URL_REGISTRY` | (bundled) | Override path for the wire-level URL classification registry |
| `NOVAFABRIC_CAPSULE_DIR` | — | Capsule storage directory. Set by `nova capture` in the subprocess; used by hook loader and proxy commands. Set explicitly to redirect captures to a shared path (e.g. a shared NFS mount). |
| `NOVAFABRIC_SPAN_ID` | — | Root OTel span id injected into the subprocess by the orchestrator |
| `NOVAFABRIC_SLURM_SHARED_DIR` | — | Shared filesystem path for SLURM live tests (ops / CI use) |
| `NOVAFABRIC_SUGGEST` | — | Set to `0` to disable the post-capture `suggest-register` hint |
| `OPENLINEAGE_URL` | — | HTTP endpoint for automatic OpenLineage emission at capture time |
| `OPENLINEAGE_FILE` | — | File path for OpenLineage emission (fallback if `OPENLINEAGE_URL` not set) |
| `NOVAFABRIC_DASHBOARD_AUDIT_FILE` | `$NOVAFABRIC_HOME/dashboard-audit.jsonl` | Audit log destination for dashboard mutations. Overrides `NOVAFABRIC_HOME` for this path only. |
| `NOVA_WATCHER_BACKEND` | `auto` | Capsule-index watcher backend (`auto`, `polling` or `watchdog`); an unknown value is refused. `auto` uses watchdog when installed, else polling. `nova ingest-capsule --watch --backend` overrides it; `nova serve` has no such flag. |
| `NOVA_WATCHER_INTERVAL` | `2.0` | Poll interval in seconds for the capsule-index watcher; an explicit `--interval` flag wins. |
| `NOVA_CONTENT_INDEX` | on | Set to `off` to disable content indexing at ingest (experimental, ADR-0204) |
| `NOVA_CONTENT_INDEX_MAX_DOC_KB` | `64` | Per-doc text cap for the content index (operator tuning) |
| `NOVA_CONTENT_INDEX_MAX_DOCS` | `10000` | Per-capsule doc cap for the content index (operator tuning) |
| `NOVA_CONTENT_INDEX_MAX_RUN_KB` | `32768` | Text indexed from one run's record files (experimental); `capsule.yaml` is not counted |
| `NOVA_INDEX_MAX_MANIFEST_KB` | `4096` | Largest `capsule.yaml` the runs list and the content index read (experimental) |
| `NOVA_CONTENT_INDEX_MAX_LINE_KB` | `16384` | Largest record (one JSONL line) the content index reads (experimental) |
| `NOVA_CONTENT_INDEX_MAX_LINE_VALUES` | `1000000` | Most values in one record, counted as its `{`, `[` and `,` characters (experimental) |

---

## Cost analytics (experimental)

Beyond the offline `nova cost estimate` and the ClickHouse-backed `nova cost
report` (both covered in the [CLI reference](cli-reference.md#nova-cost-report)),
four additional `nova cost` subcommands report **descriptive** cost evidence over
records you already hold. Each is **experimental**, read-only, and never a verdict —
none applies a threshold, quota, or pass/fail; whether a figure is acceptable is
the operator's call. Each also takes `--json`.

- **`nova cost attribute <runs.json>`** (ADR-0146, NF-148) — splits recorded spend
  into productive vs wasted outcomes with a per-status breakdown, from a
  `{runs: [{run_id, status, cost}], productive_statuses?}` document.
- **`nova cost fairness <totals.json>`** (ADR-0146, NF-150) — per-agent fairness
  ledger (each agent's share, Gini coefficient, max/mean ratio) over per-dimension
  resource totals (`cost` / `energy` / `calls`) in a `{totals: {dimension: {agent:
  total}}}` document.
- **`nova cost usage-breakdown <capsule|usage.json>`** (ADR-0132) — token usage-type
  composition of a capsule (each usage type's share, cached-read ratio, reasoning /
  multimodal flags). Composition only — no cost, no verdict; honours "absent !=
  zero". The shares are of the sum of the reported categories, which can overlap:
  `counted_tokens` is not a distinct or billable token count.
- **`nova cost rollup <delegation.json> <capsule|attribution.json>`** (ADR-0146,
  NF-142) — rolls the per-agent `cost_attribution` facet (NF-141) **up** the
  acted-as delegation chain (ADR-0106): each hop's own cost and subtree cost, plus a
  conservation block (root subtree vs run total, exact `Decimal` equality) that
  names unchained and unattributed cost. Cycles and broken chains are reported as
  findings (`basis: partial`), never a crash. Report-only — nothing is written to
  the capsule, and grant signatures are not re-verified.

See the [CLI reference](cli-reference.md#nova-cost-attribute-experimental-adr-0146)
for flags, input shapes, and exit codes.

---

## What shipped experimental in v0.59

v0.59.0 added a large cohort of **experimental** command groups — first slices of
the Langfuse-parity ADRs (0112–0141) plus interop and forensics surfaces. All are
additive, off unless you opt in, and their interfaces may change. This guide does
not duplicate them; each is fully documented in the
[CLI reference](cli-reference.md), and the grouped overview lives in the
[v0.59.0 release notes](releases/v0.59.0.md):

| Area | Commands / surfaces (all experimental) |
|---|---|
| Prompt lifecycle | `nova prompt register/get/list/history/diff/compose/tree`, `nova label` (deployment labels + protected maker-checker moves) |
| Evaluation & annotation | `nova eval score config`, `nova annotate`, `nova score submit` (+ `novafabric.scores.submit`), `nova comment`, `nova experiment run/compare` |
| Capture completeness | `nova session new/add/list/reindex/show/replay/export/verify-bundle/import`, `nova graph agent`, `nova capture --capture-media` + `nova media list`, `--environment`, variant attribution (`--experiment`/`--variant`), observation log levels, `nova validate --schemas` |
| Offline analytics | `nova query`, `nova view`, `nova trend`, per-usage-type token accounting, `nova pricing` + `nova cost estimate` |
| Governance | `nova retention plan/apply/status/explain`, PII masking plugins (`--masker`), the budget promotion gate (Rego), `nova events` webhooks, SCIM 2.0 provisioning, partial SAML SSO (metadata + assertion-validation policy; live assertion consumption shipped opt-in in v0.73.0 and is off by default) |
| Portability & interop | `nova export --html`, `nova export-blob` + manifest `nova verify`, OTLP GenAI-span ingest (`POST /api/otlp/v1/traces`), `nova eval import-inspect/export-inspect`, `nova diagnose --intervene`, `nova pii status` |

---

## What shipped in v0.75–v0.94

A second large cohort landed after v0.59, mostly ADR-0101 (attribution/root-cause)
and a set of standalone trust primitives. All are **experimental**; some are
CLI-exposed today, others are **Python-API only** — no `nova` subcommand wraps
them yet, so build against the module, not a shipped command:

| Capability | Status | Where |
|---|---|---|
| Counterfactual root-cause search (ADR-0101 NF-018/020) | **CLI**, experimental | `nova diagnose <run-id> --search-root-cause [--max-interventions N]` — sweeps ranked causal-root candidates with bounded intervention replays until one confirms |
| Causal-graph back-trace (ADR-0101 NF-019/022) | Python API only | `diagnose.causal_root_candidates()` — used internally by `--search-root-cause`; no direct CLI verb |
| Span-level claim-grounding audit (ADR-0101 NF-021) | Python API only | `diagnose.audit_claims()` — flags a model-span claim `ungrounded` when no tool-span evidence precedes it; not wired into `nova diagnose` output yet |
| NATS lineage consumer (cap-006, ADR-0061/0066/0219) | **CLI**, experimental | [`nova lineage consume`](#nova-lineage-consume-experimental) |
| EU AI Act per-run log records for an authority's access request (Art. 21(2)) | **CLI**, experimental | `nova euaiact export` / `nova euaiact status` (configuration only) |
| EU AI Act Art. 12 record-keeping report per capsule (refuses a capsule whose seal fails) | Python API only | `compliance/export/euaiact_art12.py` (`build_art12_report`) |
| Compliance cohort (ISO 42001, Art.72 PMM, GPAI Art.53, NIST GenAI/CSA) | **CLI**, experimental | `nova export-compliance {iso42001,pmm,gpai53,genai-profile}` |
| ISO/IEC 42005 impact-assessment skeleton | Python API only | `compliance/export/iso42001.py` (`build_iso42005_impact_assessment`) |
| Portable agent-passport projection (ADR-0149) | **CLI**, experimental | `nova passport issue` / `nova passport verify` |
| SAML SSO (ADR-0138) | **CLI**, experimental, partial | `nova server saml-metadata` emits SP metadata only; assertion-consumption is opt-in server config, not a CLI verb |
| x509 certificate-pinned signing identity (ADR-0055) | Python API only | `trust/novaseal/x509_identity.py` |
| x509 CA-bundle signer chain validation (ADR-0055 trust step 2) | **CLI**, experimental | `nova verify --ca-bundle <pem>` (or `ca_bundle:` in `novaseal.yaml`); library: `validate_certificate_chain()` in `trust/novaseal/x509_identity.py` |
| Crypto-agility hybrid-signature envelope (ADR-0072) | Python API only | `trust/novaseal/hybrid_signature.py` |
| `did:key` + Verifiable Credentials (ADR-0075) | Python API only | `trust/did.py` |
| "Acted-as" delegation chains (ADR-0106) | Python API only | `trust/delegation.py` |
| Transparency-log witness cosigning (ADR-0097) | Python API only | `trust/novaseal/witness.py` |
| Jurisdiction site-seals: a signed jurisdiction claim, [not proof of residency](ops/data-residency.md#what-each-level-of-assurance-needs) (ADR-0077) | Python API only | `compliance/sovereignty.py` |

The Python-API-only rows above have no `nova` command and no dashboard panel —
they are real, tested modules (see the corresponding ADR for design intent),
but there is no shipped end-user workflow around them yet. Do not follow a
tutorial that shows a `nova` command for them; none exists. See
[Python API](python-api.md) and [`docs/developer-guide.md`](developer-guide.md)
for the module-level detail.

---

## Summary and next steps

You now have the full shipped `nova` command surface, organized around the five
primitives:

| Primitive | Commands |
|---|---|
| **Run Capsule** | `nova capture`, `@agent` decorator, runners, `nova validate`, `nova scan-secrets` |
| **Replay** | `nova replay` (forensic / mocked / semantic / exact; intervention experimental), `nova diff` |
| **Lineage** | `nova lineage provenance / blast-radius / replay-chain / time-travel / import / emit-openlineage` |
| **Evidence Bundle** | `nova redact`, `nova export-evidence` |
| **Asset Registry** | `nova register`, `nova suggest-register`, `nova list`, `nova inspect`, `nova promote`, `nova rollback`, `nova eval`, `nova report` |

Two journeys branch from the Run Capsule: **Capture → Replay → Diff** (developer:
what happened, what changed?) and **Capture → Seal → Verify → Audit** (trust: can I
preserve and verify it later?). Sealing is opt-in and `experimental` — see
[Cryptographic sealing](#cryptographic-sealing-experimental). Everything above
runs locally today, offline, with no accounts and no telemetry.

**A good next move, depending on your goal:**

- **Wire a CI regression gate** — capture a baseline, replay in `mocked` mode
  after a change, and run `nova diff --assert-no-regressions`. Add
  `nova scan-secrets --fail-on high` as a second gate.
- **Produce audit evidence** — `nova redact` then `nova export-evidence`, and
  hand the ZIP to a reviewer who runs `nova verify` on it (`sha256sum` and an ed25519 verifier
  alone check only digests and signatures).
- **Understand impact before a change** — run `nova lineage blast-radius` on the
  asset you are about to update.

**Where to go from here:**

- [Getting Started](getting-started.md) — narrative walkthrough from install to first capsule
- [Concepts](concepts.md) — capsule structure, replay modes, lineage edge types
- [Local Dashboard](dashboard.md) — full capability matrix vs CLI, security model
- [Python API](python-api.md) — programmatic usage
- [Architecture](./architecture.md) — how the subsystems fit together
- [Writing a hook plugin](integrations/writing-a-hook-plugin.md) — extend capture to new transports
- [Tutorials](tutorials/README.md) — getting started, why NovaFabric, capture internals, multi-agent, cluster scale, Langfuse comparison
- [ROADMAP.md](../ROADMAP.md) — what is planned, including the NovaSeal seal layer and cluster-scale tiers
