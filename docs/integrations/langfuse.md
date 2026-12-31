# Langfuse export (OTLP/HTTP)

**Status: experimental.** Python API only; there is no `nova` command for it. It was tested
on 2026-12-24 against a self-hosted Langfuse 4.104.0 on one Linux machine, with
[a script](../../integrations/langfuse/README.md) that you can run too. Langfuse Cloud has not
been tested.

For a walkthrough with no API key, see
[Use NovaFabric next to Langfuse](../tutorials/use-novafabric-with-langfuse.md). To see the export,
its failure cases, the prompt link and the score import checked in one command, offline and from an
installed package, run the [offline demo](../../examples/langfuse-demo/README.md); its receiver is a
stand-in, not Langfuse.

What was tested about privacy, separate projects, reliability and performance, and what was not, is
in [the test matrix](langfuse-test-matrix.md).

Send the call metadata of one Run Capsule to an OTLP/HTTP JSON traces endpoint, so a run captured
by NovaFabric can also be seen in Langfuse. Nothing is sent unless you call it: there is no
setting or environment variable that turns it on.

The other direction, reading a trace from Langfuse, is [Langfuse import](langfuse-import.md).

```python
import base64
import os

from novafabric.interop.otlp_export import build_trace_request, export_capsule

capsule = "path/to/capsule"
sign_in = f"{os.environ['LANGFUSE_PROJECT_ID']}:{os.environ['LANGFUSE_SECRET_KEY']}"
headers = {
    "Authorization": "Basic " + base64.b64encode(sign_in.encode()).decode(),
    "x-langfuse-ingestion-version": "4",
}

# Look at exactly what would be sent. No network.
request = build_trace_request(capsule)

result = export_capsule(
    capsule,
    "https://cloud.langfuse.com/api/public/otel/v1/traces",  # the full URL; nothing is appended
    headers=headers,
)
print(result.status, result.spans_sent)
```

The endpoint and the version header follow Langfuse's
[OpenTelemetry guide](https://langfuse.com/integrations/native/opentelemetry) as read on
2026-12-22. Check it for your region and version. The exporter adds no authentication of its own;
it sends the headers you pass.

**The key decides the project.** With the project id as the user name, as above, Langfuse answers 403
to a key of another project; the exporter reports `rejected` and does not retry. Do not send the key as
`Bearer` with a `langfuse-project-id` header instead: Langfuse 4.104.0 ignores that header beside a
project's key, so with the wrong key it accepts the export into the other project. The
[live check](../../integrations/langfuse/README.md) tested both on 2026-12-24.

The HTTP library writes the full endpoint URL to its log at level `INFO`. The receipt leaves the path
out; if yours holds something private, raise the level of the `httpx` logger.

Do not point it at a project that already receives the same run from Langfuse's own
instrumentation, or each call appears twice.

## Versions

Tested means: [the live check](../../integrations/langfuse/README.md) passed with it on 2026-12-24.
The third column is what Langfuse says, read on the same day in its
[self-hosted compatibility matrix](https://langfuse.com/self-hosting/upgrade/versioning#sdk-server), its
[Cloud compatibility page](https://langfuse.com/docs/compatibility) and its
[OpenTelemetry guide](https://langfuse.com/integrations/native/opentelemetry). We did not test it.

| Part | Tested | What Langfuse says |
|---|---|---|
| Langfuse, self-hosted | 4.104.0 | v3 takes OTLP traces from 3.22.0 and gets security patches until 2027-01-31 |
| Langfuse Cloud | not tested | v4 only since 2026-11-16 |
| Trace export, OTLP/HTTP JSON with `x-langfuse-ingestion-version: 4` | yes | also takes protobuf, not gRPC; without the header a trace can show up to 15 minutes late |
| Read-back, `/api/public/v2/observations` | yes | v4 only; the older read endpoints are gone from v4 |
| Scores, `/api/public/v3/scores` | yes | on v3 and v4 |
| Langfuse's Python SDK | 5.3.0 | v5 needs Python 3.11 and a self-hosted 4.59.0 or later; v4 works with both servers |
| Langfuse's JS/TS SDK | not tested | v6 needs Node.js 22 and a self-hosted 4.59.0 or later |

The exporter needs none of the SDKs. Langfuse releases often: 4.105.0 came out on the day of our test
and was not tried.

## Protobuf instead of JSON (experimental)

Some receivers take binary OTLP only. Pass `encoding="protobuf"` to `export_capsule`,
`deliver_capsule`, `ExportQueue` or `export_to_mlflow` to send the same request as
`application/x-protobuf`:

```python
export_capsule(capsule, endpoint, headers=headers, encoding="protobuf")
```

It needs the `otlp` extra (`pip install 'novafabric[otlp]'`); without it the call raises
`OtlpExportError` before anything is read or sent. What is sent and what is refused do not change.
The 4 MiB limit counts the bytes of the chosen form. A 200 whose content type is not
`application/x-protobuf` is `unconfirmed`, because an accepted protobuf reply can be empty.

This form is tested against a local fake receiver only, not against any product. JSON stays the
default.

## Retry, queue and receipt

`novafabric.interop.otlp_delivery` sends the same request under the same refusals, retries it and
writes a receipt:

```python
from novafabric.interop.otlp_delivery import ExportQueue

pending = ExportQueue(
    "https://cloud.langfuse.com/api/public/otel/v1/traces",
    allowed_hosts=["cloud.langfuse.com"],  # required: the endpoint's host must be listed
    receipt_dir="otlp-receipts",           # required: not inside a capsule
    headers=headers,                       # as above
)
pending.submit(capsule)                    # sends nothing
for result in pending.drain():             # sends, in your thread
    print(result.status, result.attempts, result.receipt_path, result.error)
```

For one capsule, `deliver_capsule(capsule, endpoint, allowed_hosts=..., receipt_dir=...)` does the
same without a queue.

- **The queue is in memory.** It holds at most `max_pending` capsules (100 by default, at most
  1000) and raises `ExportQueueFullError` rather than wait or drop one. Nothing is sent until
  `drain()`; what is still waiting when the process ends is gone. There is no background thread.
- **Retries** resend the same bytes after HTTP 429, 502, 503 or 504, a failed connection, or a
  connection that closes or times out without an answer. `max_attempts` is 3 by default and at
  most 5. The wait is random, under a ceiling that starts at 0.5 s and doubles up to 8 s, and is
  at least `Retry-After` (capped at 30 s). A
  partial success, any other status and an unreadable reply are not retried.
- **Duplicates are possible.** A resend carries the same trace and span ids; in our test
  Langfuse merged them. Until its ClickHouse has done so, its API can list a call twice.
- **A receipt** is one JSON file per delivery, mode `0600`, in `receipt_dir`. It records the run
  id, seal status, destination (scheme, host and port only), SHA-256 of the request, span counts,
  each attempt's time and status, the outcome, `possibly_delivered` and `possibly_duplicated`. It
  holds no header value and no request body. It is written before the first send, so
  `"outcome": "sending"` in a file whose process has ended means delivery is unknown.
- A receipt is **not evidence**: it is unsigned, not part of the capsule or an Evidence Bundle,
  and says only what the sender saw. Nothing reads the trace back from Langfuse, and receipts are
  never deleted for you.

In `drain()`, a capsule that cannot be sent has status `refused` and the reason in `error`. If a
receipt cannot be written after a request left, the result keeps the status of the last attempt
and `error` says the request was sent; `deliver_capsule` raises `ReceiptWriteError` instead.

## What leaves the machine

One trace: a root `invoke_agent` span, one span per recorded model call and one per tool call.

Sent: provider, operation, model names, agent name, run id, tool names, token counts, finish
reasons, severity, recorded outcome, start and end times, span ids, and the NovaFabric version,
mapping version and convention maturity labels.

A capsule that NovaFabric did not capture itself says so on every span, in
`novafabric.capture_mode`: `otel-import` for one made from imported spans, `manual` for one put
together by hand or from a report. Those spans repeat what another tool claimed; NovaFabric did not see the
calls. A span without the attribute is from a capsule NovaFabric captured, from one that names no
mode, or from an older NovaFabric version that did not mark imports. This was checked on the request, not on a running Langfuse.

Not sent, at every capture level: prompts, responses, tool arguments, tool results, error text,
files, environment or seal material. Names are passed through the secret rules and cut to 256
characters. **They are still your data:** a tool or agent name that describes a customer or a
project is sent as written.

The endpoint must be `https`, or `http` to this machine. It may not hold credentials or a query.
Redirects are not followed, and proxy variables and `.netrc` are not read, so a network that
needs a proxy is not supported yet.

The capsule is only read. A capsule whose seal does not verify, or does not cover its model and
tool records, is refused. An unsealed capsule is exported and reports `seal_status="absent"`. The spans are a view of the capsule, not evidence:
the receiver can change or drop them.

## Status values

Each `export_capsule` call sends one request. It retries, queues and writes nothing; for that see
[Retry, queue and receipt](#retry-queue-and-receipt), which reports the same values.

| `status` | Meaning |
|---|---|
| `accepted` | The endpoint answered 200 with an OTLP reply. This does not show what it stored. |
| `partial` | It rejected some spans; see `rejected_spans`. Do not resend the request. |
| `retryable` | HTTP 429, 502, 503 or 504. You may send it again later. |
| `rejected` | Any other HTTP status, including 401, 500 and redirects. |
| `unreachable` | Nothing was sent: no connection was made, or this computer had no thread or file handle left for it. |
| `unconfirmed` | Sent, or partly sent, with no usable answer. It may or may not have arrived. |

`skipped_lines` is the number of lines of the capsule's record streams that could not be read, or
are longer than 16 MiB: no span was sent for them, and `accepted` says nothing about them.

`untimed_spans` is the number of spans sent without a start time, an end time or both, because the
capsule records none or records one that OTLP cannot carry (not ISO 8601, before 1970 or after
2554). No time is made up, and `accepted` does not mean the receiver can place these spans in time.

An unusable capsule, endpoint or header, or a request over 10,000 spans or 4 MiB, raises
`OtlpExportError` before anything is sent. So does a capsule of which more than 128 MiB would have
to be held in memory, without its prompts and results, which are read past, and one with a record
stream that is there but cannot be read, such as a link or a file without read permission. The timeout (`timeout_s`, 10 s by default) applies to
each network step. An attempt that has connected is cut after four times that, also when the receiver
answers a byte at a time, and its status is `unconfirmed`. With the defaults, a delivery with retries
therefore ends within about three minutes: three attempts of at most 40 s and two waits of at most
30 s.

A header value with leading or trailing spaces or tabs is refused, so strip a key you read from a
file.

### What Langfuse answers

This is how Langfuse 4.104.0 answers an export, and what you see here:

| Answer | When | `status` | Sent again |
|---|---|---|---|
| 200 | stored as a file and queued; its worker makes the trace later | `accepted` | no |
| 400 | not readable, a span without ids, or a version header above 4; the whole request is refused | `rejected` | no |
| 401 | unknown key | `rejected` | no |
| 403 | key of another project; on Cloud also a used-up plan | `rejected` | no |
| 404, 405 | project not found, not a `POST` | `rejected` | no |
| 413 | over the server's limit, 512 MiB by default | `rejected` | no |
| 429 | Cloud only: too many requests in this minute | `retryable` | after `Retry-After` |
| 500 | an error the server did not expect; the request may have been stored | `rejected` | no |
| 503 | its database is down, or its object store asks it to slow down (`Retry-After: 2`) | `retryable` | yes |

"Sent again" is for `ExportQueue` and `deliver_capsule`. A proxy in front of Langfuse can give other
answers, such as 502 or 504. NovaFabric keeps the number of an answer, never its text, so for the
reason of a 400 look in Langfuse's own log, which has most of them.

The table is read from Langfuse's source at that version, and our offline tests use answers written from
it. The [live check](../../integrations/langfuse/README.md) compared these with a running 4.104.0 on
2026-12-26: the 200, the 400s, the 401, the 403 for another project and the 405. The others were not
tried. Langfuse does not use `partial` here: one bad span refuses the whole request.

## How a capsule and a Langfuse trace relate

**Status: experimental.** Nothing joins the two automatically, in either direction. To check
which capsules belong to traces you have read, see [the correlation receipt](#correlation-receipt).

- **Exported to Langfuse:** the trace and span ids are computed from the run id, so sending the same
  capsule again gives the same ids. To find the capsule of a trace, read `gen_ai.agent.id` in the
  metadata of its root observation: it is the run id.
- **Captured while Langfuse's SDK traces the same run:** two separate records. Neither holds the
  other's id, so note both yourself. The check
  [`coexist`](../../integrations/langfuse/README.md#one-run-both-tools) runs such an agent under
  `nova capture`.
- **Imported from Langfuse's SDK:** the capsule does not keep the Langfuse trace, span or session
  id, unless the code that writes it asks for the trace ids
  ([below](#correlation-receipt)). Exported again, it is a new trace with ids of its own.
- **One trace in several requests** is one capsule per request. A later one never changes an earlier
  capsule, sealed or not, so its seal stays valid. A request that holds only spans that group calls
  makes no capsule.
- **The same trace id from two senders** proves nothing about them. In separate requests they are
  separate capsules. In one request they are one capsule that names both senders in
  `metadata.otlp.producers`.
- **Several traces of one Langfuse session** are not linked to each other.

The [user guide](../user-guide.md#seal-an-otlp-trace-export-as-evidence-experimental) lists what the
import does with repeated spans, missing parents and mixed traces.

### Correlation receipt

*Experimental; not in a release yet. A Python function; there is no command.*

`correlate_traces` says which of your capsules claim which traces you have read, and how far the
two agree. It reads capsules, opens no connection and writes nothing; a sealed capsule is not
touched, and one whose seal does not verify is refused.

```python
from novafabric.interop.langfuse_correlate import TraceSighting, correlate_traces

# `read` is what read_observations returned; name the server as you like.
sighting = TraceSighting.of("https://langfuse.internal", read)
report = correlate_traces(["client-runs/01J..."], [sighting])
for found in report.correlations:
    print(found.state, found.trace_id, [c.run_id for c in found.capsules])
```

| How the capsule was made | What names the trace | What can be counted |
|---|---|---|
| `nova capture`, then exported | `derived_id`: the ids the exporter computes from the run id | Which observations are missing or unexpected |
| Imported over OTLP with `keep_trace_ids=True` | `preserved_id`: the sender's trace id, in `metadata.otlp.trace_ids` | Nothing: the capsule holds no observation ids |
| Imported without it (the default, also by `nova serve`) | Nothing | The trace reads `orphaned` |

| State | Meaning |
|---|---|
| `linked` | One capsule claims the trace and nothing seen speaks against it |
| `partial` | One capsule claims it; observations are missing, or a read stopped early |
| `ambiguous` | Several capsules claim the trace id, a preserved id was seen on several servers or projects, or the trace holds observations that the exported run does not. Nothing is picked |
| `orphaned` | No given capsule claims the trace |
| `pending` | A capsule claims a trace id that no reading has |

Readings of one trace of one project of one server are put together, so a trace read in batches or
read twice is one entry, and the same facts give the same `receipt_id`. Sessions, names and times
are never used to join. A receipt is unsigned and is kept where you put it; its format is
[`langfuse-correlation-v0.schema.json`](../../schemas/langfuse-correlation-v0.schema.json).
**A link says that ids match, not that the trace is true or whole:** a sender chooses its ids.

To keep the trace ids of an import you write yourself:

```python
write_ingest_capsule_finalized(result, runs, keep_trace_ids=True)
```

Only ids of the W3C shape (32 lower-case hex digits, not all zeros) are kept, at most 32, and
either all of a capsule's ids or none. Span and observation ids are never kept.

## Which Langfuse prompt a run used

**Status: experimental; first ships in v0.124.0.** Tested with spans recorded from Langfuse's
Python SDK 5.3.0. [The live check](../../integrations/langfuse/README.md) passed for it on
2026-12-24, with that SDK and a self-hosted Langfuse 4.104.0. Langfuse Cloud was not tried.

When a model span sent to the [OTLP import](../user-guide.md#seal-an-otlp-trace-export-as-evidence-experimental)
carries Langfuse's
[prompt attributes](https://langfuse.com/integrations/native/opentelemetry#observation-level-attributes)
(`langfuse.observation.prompt.name` and `.version`, or `langfuse.prompt.name` and `.version`),
the capsule keeps them on that model call, under `otlp.unmapped`. The dashboard shows them on the
call in the trace's Thread tab and in the capsule inspector:

```text
Langfuse prompt movie-critic, version 3 (stated by the source, not checked)
```

- It is what the sender wrote. NovaFabric does not ask Langfuse whether the version exists, what
  its text is, or which label pointed at it, so there is no content hash.
- It is not a recorded asset: `assets.jsonl` and `lineage.jsonl` do not get it, and `nova diff`
  does not compare it. To pin a version with its hash, register the prompt and call
  [`record.asset`](../python-api.md#recordassetref).
- Only a span that is imported as a model call can carry it: one with `gen_ai.*` or OpenInference
  attributes, or a `generation` or `embedding` of the Langfuse SDK. On any other span the prompt is
  not kept.
- From the SDK's own spans the import takes the type (`generation`, `embedding` or `tool`), the
  model, the input and output token counts (numbers only) and the outcome. Input and output are
  withheld like any other content: those of a `tool` as the arguments and result of the call, the
  others as messages. Model parameters, cost and other usage counts are not
  imported, and spans that only group calls are skipped.
- A run captured with `nova capture` does not get it by itself: capture does not read
  Langfuse's objects. Call
  [`record.external_prompt`](../python-api.md#recordexternal_promptprompt--requested_ref-registrynone)
  where your code loads the prompt, or
  [`record.skill`](../python-api.md#recordskillref-path--promptnone) for a skill file held as a
  prompt (both experimental, not in a release yet). They record the version, a digest of the
  text, the label asked for and whether the SDK fell back.
- A name over 256 characters is withheld like message content. A credential in the name is
  redacted by the [usual scan](../user-guide.md#seal-an-otlp-trace-export-as-evidence-experimental).

The model and tool records of an import of Langfuse spans are **partial** and do not pass the full
record schemas: the spans do not give every required field (for example the response model), content
is withheld by default, and a tool record has no `transport` or `mutates`, and no `arguments` or `result`
unless content is stored and the value is an object. See
[imported records](../user-guide.md#seal-an-otlp-trace-export-as-evidence-experimental).

## Read an exported score file

**Status: experimental.** Python API only. Tested on 2026-12-24 with a file from the public API of a
self-hosted Langfuse 4.104.0: numeric, categorical and boolean scores, on a trace and on an
observation ([the live check](../../integrations/langfuse/README.md)). Other score shapes follow
Langfuse's published OpenAPI document only. The file you get from the export button in Langfuse's
web page and Langfuse Cloud were not tried.

`read_langfuse_scores` maps a file you already exported (a JSON array, one API page, or JSON
Lines; CSV is not read) onto NovaFabric score records. It makes no network call, needs no
credential and writes nothing. `import_langfuse_scores` then appends them to one capsule's scores.

To export the scores of one trace with Langfuse's public API:

```bash
curl --fail --user "$LANGFUSE_PUBLIC_KEY:$LANGFUSE_SECRET_KEY" --output scores.json \
  "$LANGFUSE_BASE_URL/api/public/v3/scores?limit=100&fields=subject&traceId=$TRACE_ID"
```

`fields=subject` is needed: without it Langfuse leaves out what a score is about, and every record
is reported as `no_target`. A page holds at most 100 scores; if `more_pages` is true, ask for the
next one with `&cursor=` and the `meta.cursor` of this one, and import each file.

**Say which project the file is from.** A run that you exported to two Langfuse projects has the
same trace id in both, and score ids are unique within one project only. With
`project_id="..."`, `read_langfuse_scores` does not map a record of another project
(`other_project`) or one that names none (`project_not_stated`). Without it, a file that names more
than one project is refused, and `result.project_id` is the project the file names. The score log does
not name the project, but a score id that two projects share is imported as two scores.

A Langfuse score does not say which NovaFabric span or capsule it is about, or which evaluator
and eval card produced it. You supply those; nothing is guessed:

```python
from novafabric.eval.scores import ScoreSource
from novafabric.interop.langfuse_scores import (
    EvaluatorBinding,
    import_langfuse_scores,
    read_langfuse_scores,
)

result = read_langfuse_scores(
    "scores.json",
    project_id="your-langfuse-project-id",
    # ("observation" or "trace", Langfuse id) -> digest of your span or capsule
    subjects={("observation", "obs-1"): "sha256:" + "a" * 64},
    # (score name, Langfuse source) -> who scored it
    evaluators={
        ("helpfulness", "EVAL"): EvaluatorBinding(
            evaluator_id="helpfulness-judge",
            eval_card_digest="sha256:" + "c" * 64,
            source=ScoreSource.JUDGE,
        )
    },
)
for item in result.mapped:
    print(item.score.name, item.score.value, item.not_carried)
for item in result.unmapped:
    print(item.index, item.reason)

for item in import_langfuse_scores("path/to/capsule", result):
    print(item.langfuse_id, item.status, item.grade)
```

A subject must belong to the capsule. For a trace, use
`novafabric.eval.annotation_store.annotation_subject_digest(capsule)`; for an observation, a
`sha256:` digest that the capsule records for that call, such as a tool call's
`io.novafabric.result_digest`.

**Not every call has one.** `record.tool` functions and the LangChain, OpenAI Agents and Google ADK
tools get a `result_digest` below `NOVA_CAPTURE_LEVEL=forensic`, where it stands in for a result that
is not stored. There is none at `forensic` or `air_gapped`, where the result itself is stored, nor for
a call that failed, a result over 64 KiB or one that is not JSON. An MCP tool call and a model call
have none at any level.

If you need scores on single tool calls, capture at the default level. Otherwise leave the observation
out of `subjects`: the score is reported as `subject_not_bound`. A digest you compute yourself gives
`subject_not_in_capsule`. Do not use the digest of the whole capsule: the score is about one call, not
the run. Two calls that returned the same value have the same digest, so their scores cannot be told
apart by subject.

- `ANNOTATION` scores are recorded as `human`. For `API` and `EVAL` you must declare `source`.
- A categorical label is kept only if it is listed in `categories`, because Langfuse accepts
  any string there.
- Comments, metadata, author ids, `TEXT` scores and corrections are not kept. `not_carried`
  lists the names of dropped fields, not their content.
- Session and dataset-run (experiment) scores are not mapped.
- A score id that the [secret rules](../user-guide.md#seal-an-otlp-trace-export-as-evidence-experimental)
  take for a key is not kept: the reason is `id_looks_like_a_secret`, and only `index` says which
  record it is. The ids Langfuse makes pass; an id of your own with 64 hexadecimal digits, or 40
  random letters and digits, does not.
- `more_pages` is true when the file is an API page that says more pages exist.
- The file is limited to 8 MiB and 10,000 records.
- The `score_id` depends only on the subject, the Langfuse score id and the project the record
  names, and `external_ref` is `langfuse:<score id>`. Importing the same file again adds nothing: each status is
  `already_imported`. Writers of one capsule's scores take turns, so two imports at the same time
  add each score once; where there is no turn is listed under
  [score submission](../python-api.md#score-submission).
- A score that has another value or evaluator than at its first import is a `conflict` and is not
  written, because a file does not say which one is newer. To record the change, submit a
  [correction](../python-api.md#score-submission) with `supersedes`. A score deleted in Langfuse is only missing
  from the file: what was imported before stays.
- `subject_not_in_capsule` means the score is about something else than this capsule, and
  `rejected` that your score config does not allow the value.
- The scores of a sealed capsule are kept outside it, so its seal stays valid.

Every imported score has the grade `imported_unverified`. A record is a statement taken from your
file and your bindings, not evidence that the evaluation ran or was correct. The grade is in the
result only; in the score log, `external_ref` shows where a score came from.

An imported annotation is not a recorded human review. The
[promotion dossier](../cli-reference.md#nova-seal-verify-capsule-id---offline) shows it with
`"imported": true`, and keeps human review under `not_assessed` unless a review was also recorded
here. `nova eval inter-rater`, `nova eval suite-chain verify` and `nova eval score list` name
imported scores too.

### Keep a receipt of the imported scores

**Status: experimental.** Python API only. Not yet run by the live check: tested offline, also with
the score file of Langfuse 4.104.0 named above.

`build_langfuse_receipt` takes the capsule, the score file and the same bindings, and returns a
detached record: each mapped score with its digest and how the capsule's score log holds it, the
capsule digest and the digest of the file. It writes nothing; save the text where you keep evidence.
`check_langfuse_receipt` compares it with the capsule again, with no Langfuse. Import first.

```python
from pathlib import Path

from novafabric.interop.langfuse_receipt import (
    LangfuseEvalReceipt,
    build_langfuse_receipt,
    check_langfuse_receipt,
)

receipt = build_langfuse_receipt(
    "path/to/capsule", "scores.json", subjects=subjects, evaluators=evaluators
)
Path("receipt.json").write_text(receipt.model_dump_json(indent=2), encoding="utf-8")

saved = LangfuseEvalReceipt.model_validate_json(Path("receipt.json").read_bytes())
check = check_langfuse_receipt(saved, "path/to/capsule", "scores.json")
print(check.ok, check.capsule_matches, check.source_matches, check.changed, check.all_recorded)
```

`subjects` and `evaluators` are the two mappings shown above.

| Status | The capsule's score log |
|---|---|
| `recorded` | holds this record, and nothing corrects it |
| `differs` | holds another record under this id |
| `missing` | has no record of it: not imported, or about another capsule |
| `superseded` | holds a later record that corrects or withdraws it |
| `ambiguous` | holds different records under this id |

- `check.ok` is true only if the capsule matches, the file matches (when you give it), nothing
  changed, and `check.all_recorded` is true: the receipt states at least one score and every one is
  `recorded`. A receipt made before the import, or one with no score, is not ok. Records listed
  under `unmapped` do not count.
- `check.changed` lists the score ids whose record or status is no longer what the receipt states.
- Records that are not mapped, for example a dataset-run score, are listed under `unmapped` with
  their reason. Langfuse datasets and experiments themselves are not read, so the receipt names no
  dataset or experiment version.
- The receipt is unsigned, so it is as trustworthy as the place you keep it; a score removed from
  the receipt itself is not noticed. It does not show that an evaluation ran or was right.
- A capsule whose seal does not verify is refused. The format is
  [`schemas/langfuse-eval-receipt-v0.schema.json`](../../schemas/langfuse-eval-receipt-v0.schema.json).
