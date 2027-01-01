# OTLP ingest: traces and logs

[Architecture, as built](README.md) › OTLP ingest

> Verified against code on 2026-11-27; step 2a (OTLP content defaults), the content audit
> record and the start-up warning added 2026-12-12.

`nova serve` accepts OpenTelemetry data on two routes, and they put it in two
different places:

| Route | What it accepts | Where it goes | Status |
|---|---|---|---|
| `POST /api/otlp/v1/traces` | `ExportTraceServiceRequest`, OTLP/HTTP JSON or protobuf | A **new** Run Capsule per export, or per trace with `NOVA_OTLP_SPLIT_TRACES=1` | experimental |
| `POST /api/otlp/v1/logs` | `ExportLogsServiceRequest`, OTLP/HTTP JSON or protobuf | An append-only **sidecar** log store outside every capsule | experimental |

The split exists because a capsule is written once. Trace ingest can always
create a fresh capsule. A log record usually belongs to a run that already has a
capsule, and that capsule may be sealed, so the record cannot go into it
(ADR-0293).

![OTLP ingest: traces become a new capsule, logs go to a sidecar](../assets/architecture/otlp-ingest.svg)

```mermaid
flowchart LR
    X["OTel exporter<br/>SDK or Collector"] -->|POST /api/otlp/v1/traces| A{"token +<br/>scope operate"}
    X -->|POST /api/otlp/v1/logs| A
    A -->|traces| G["genai_ingest<br/>≤16 MiB · keep GenAI spans"]
    G -->|"≥1 GenAI span, guardrail record or approval"| C["NEW capsule<br/>capsules/&lt;new ULID&gt;/"]
    G -->|"none of these"| N["no capsule written"]
    A -->|logs| L["logs_ingest<br/>≤16 MiB, ≤10,000 records"]
    L -->|novafabric.run_id| R["runs/&lt;run_id&gt;.jsonl"]
    L -->|else valid traceId| T["traces/&lt;trace_id&gt;.jsonl"]
    L -->|else| U["unlinked/&lt;YYYY-MM-DD&gt;.jsonl"]
    L -.->|"observe .seal/ only"| S[("existing capsule<br/>(sealed)")]
```

## Step by step

| # | What happens | Code |
|---|---|---|
| 1 | The exporter POSTs a trace export. Like every `serve` route, it first passes the [scope check](serve-request-path.md); both OTLP routes need `operate`. | `serve/app.py:otlp_ingest_traces`, `serve/authz.py:ROUTE_SCOPES` |
| 1a | The body is read in chunks and capped at 16 MiB — the same bound as the logs route. A larger body (declared or streamed) is a **413** before it is buffered, and nothing is written. | `serve/body_limits.py:read_body_capped`, `otel/genai_ingest.py:MAX_OTLP_TRACES_BYTES` |
| 1b | The Python import has the same 16 MiB bound: `read_otlp_export` reads a file no further, and the protobuf functions refuse larger bytes before decoding. A caller can raise it with `max_bytes`; no setting does. `ingest_otlp_json` takes a parsed value, so it cannot bound its bytes. | `otel/genai_ingest.py:read_otlp_export`, `ingest_otlp_protobuf` |
| 1c | One export holds at most 100,000 spans, on the route and in the Python import. More is a **400** on the route and `OTLPIngestError` in Python, and nothing is written; protobuf is refused before it is decoded. A Python caller can raise it with `max_spans`; no setting does (experimental). | `otel/genai_ingest.py:MAX_SPANS` |
| 1d | It also holds at most 1,000,000 list items (resource and scope blocks, spans, attributes, events, links, array values), refused the same way. A Python caller can raise it with `max_elements` (experimental). | `otel/genai_ingest.py:MAX_ELEMENTS` |
| 2 | Spans that carry at least one `gen_ai.*` attribute, or an OpenInference or Langfuse SDK attribute that maps to one, become model and tool calls. A NeMo Guardrails rail span or an OpenInference `GUARDRAIL` span that blocked, failed or does not say it passed becomes a guardrail record (experimental). Every other span is counted as skipped, never guessed at. If there is no GenAI span, no such record and no agentic-run approval (2f-2), **no capsule is written**: the response says so, counts the spans in `partialSuccess.rejectedSpans`, and the server logs a warning with counts only (experimental). | `otel/genai_ingest.py:ingest_otlp_json`, `ingest_otlp_protobuf` |
| 2a | OTLP content defaults: by default, OTLP ingest keeps span structure and keyed digests and withholds message content. Message content, tool arguments and results, the status message and unknown non-numeric values are replaced by their shape and a keyed `digest` block under `otlp.content_withheld`, before any record is written. The server's `NOVA_CAPTURE_LEVEL=forensic` (or `air_gapped`) stores them and lists the same digests under `otlp.content_digests`; the level is read per request, and no request can raise it. The manifest says which in `metadata.otlp.content` (`digest` or `full`) and names the key in `metadata.otlp.content_key_id`; the response carries `content` and `content_fields_withheld`. | `otel/content_gate.py:resolve_content_mode`, `resolve_digester`, `describe`, `keeps_value` |
| 2b | The run is `success` only when no span in the export failed and nothing shows a missing, contradictory, mixed or unknown outcome; otherwise `partial`, with fixed codes in `metadata.otlp.status_reasons`. The codes are listed in the user guide, "Seal an OTLP trace export as evidence" (experimental). | `otel/genai_ingest.py:_TraceCheck` |
| 2c | A span repeated unchanged in one request (same trace id, span id, content, resource and scope) is counted once (`metadata.otlp.spans_repeated`). Different spans with one id are all kept and grouped. Span events (but for their severity) and span links are not recorded; `metadata.otlp.span_events_not_kept` and `span_links_not_kept` count them. When the request holds several traces, each call's `parent_span_id` names a `trace.jsonl` span made for its trace (experimental). | `otel/genai_ingest.py:_drop_repeats`, `_origin_spans` |
| 2d | `metadata.otlp.producers` lists the instrumentation scopes that sent the spans, and `metadata.otlp.producer_support` says whether their versions were tested against this mapping: `tested`, `untested` or `unidentified`. It does not change the status (ADR-0344, experimental). | `otel/genai_ingest.py:_producers`, `TESTED_PRODUCERS` |
| 2e | The Airflow DAG, run, task, map index and try that a model or tool span states are kept in the record's `extensions["io.novafabric.airflow"]`, under the names an Airflow correlation receipt uses. Each name is searched for secrets first; a value a receipt would refuse is dropped, not cut. The sender's claim, joined to nothing (experimental). | `otel/genai_ingest.py:_airflow_identity` |
| 2f | The MLflow trace id of a model or tool span that MLflow's tracer made is kept in the record's `extensions["io.novafabric.mlflow"]`, with the experiment id if a span of the trace states one. MLflow makes its id from the OTLP `traceId`, which is used where the span does not state it. An id of another form is dropped, not cut, and so are two different ids for one trace. It is the only trace id of an export that a capsule holds; it joins nothing by itself (experimental). | `otel/genai_ingest.py:_mlflow_traces` |
| 2f-2 | A span's `agenticrun.uid`, `name`, `namespace` and `phase` are kept in the call's `extensions["io.novafabric.agentic_run"]`, and the uids in `metadata.otlp.agentic_run_uids`. An `agenticrun.approval.completed` span event that says `Approved` or `Denied`, on a span with no `gen_ai.*` attribute, becomes a `human_approvals.jsonl` record marked `stated_by: otlp-sender`, which no report counts as an approval, so an export that holds only the approval makes a capsule. The sender's claim, checked by nothing (experimental). | `otel/genai_ingest.py:_agentic_run`, `_approval_record` |
| 2g | The mapping reads GenAI semantic conventions 1.30.0. A scope block whose `schemaUrl` is not `https://opentelemetry.io/schemas/1.30.0` is read with the same names, and `metadata.otlp.schema_urls_unknown` lists the URL; `metadata.otlp.schema_url_missing_spans` counts the spans of blocks that state none. Nothing is refused and the status does not change. The response repeats both for the request, as `schema_urls_unknown` and `schema_url_missing_spans` (experimental). | `otel/genai_ingest.py:_schema_urls`, `schema_urls_listed`, `SCHEMA_URL` |
| 2h | Span attributes that are left out are counted in `metadata.otlp.attributes_dropped` and `attributes_dropped` in the response, once for each span that had one, and their keys are listed in `dropped_attribute_keys` (redacted and cut like names, at most 32 entries). The response's `unmapped_attribute_keys` and `content_fields_withheld` follow the same rules. The search is by pattern, so a token of no known form in a key name stays, among them a token of mixed letters and digits of 16, 24 or 48 characters that is not hex. In a span attribute key, wherever trace ingest records it, an e-mail address is written as `[REDACTED:email]` (together with any dotted words joined to it), a UUID as `[REDACTED:uuid]`, and a run of 16 or more hex digits that holds both a digit and a letter as `[REDACTED:hex]`; two keys that then read the same are told apart by a `#<number>` suffix. A key with one of these is searched for secrets before it is masked (what the search finds has that rule's mark), within the same limits as other names (a key that is not searched is kept as its length only), and is replaced whole when the search leaves a part of an address. The log ingest writes its attribute keys the same way, and tells them apart by a `~<number>` suffix. Skipped spans are not part of the count; the user guide says what else is not (experimental). | `otel/genai_ingest.py:dropped_keys_listed`, `MAX_DROPPED_KEYS`, `otel/content_gate.py:without_identifiers` |
| 3 | `write_ingest_capsule_finalized` (which the route calls; `write_ingest_capsule` is a thin wrapper over it) writes a new capsule under a fresh ULID with the native `CapsuleWriter`, environment lock and replay policy. The manifest records `capture_mode: otel-import` and `metadata.capture_level: ingested-otlp`. `metadata.otlp.environment_scope: importer` says that `env.lock` and `host` describe the importing machine, and `metadata.otlp.filled_fields` lists the fields NovaFabric filled in (experimental). The capsule then finalizes through the same path as `nova capture` (since v0.105.0): secret scan, manifest redaction, `lineage.jsonl`, residual pass, `evidence_digests`, manifest gate, and a seal **only when a signing profile exists**. The response says `"sealed": true/false`. A finalization failure keeps every ingested record, leaves the capsule unsealed, records the redacted reason in `metadata.finalization_error`, and returns it as `finalization_error` (still a 200). | `otel/genai_ingest.py:write_ingest_capsule_finalized`, `capture/finalize.py:finalize_in_process_capsule` |
| 3a | Experimental (ADR-0344): with the server's `NOVA_OTLP_SPLIT_TRACES=1` (off by default, no request parameter) steps 2 to 3 run once per `traceId`; spans without one form one group, and a group with no GenAI span, guardrail record or approval gets no capsule. Above 32 trace ids the request is not split. Capsules are written one after another, each with its own finalization and content audit record; one that cannot be written is listed with `write_error` and its spans are counted in `partialSuccess.rejectedSpans`, and the request fails only if none was written. | `otel/genai_ingest.py:ingest_otlp_json_by_trace`, `serve/app.py:otlp_ingest_traces` |
| 3b | Experimental: the request's keyed digest, bound to the credential and to the settings that change the result, is looked up in `$NOVAFABRIC_HOME/otlp-requests/index.db` before anything is written. A known request gets its capsules back (`received_again`); a missing capsule of a failed attempt is written; a deleted one is not. Copies are serialised with `flock`. The digest is `metadata.otlp.request_digest`. | `serve/otlp_resend.py:request_digest`, `exclusive`, `begin`, `slot_state` |
| 4 | The exporter POSTs a logs export. The body is read in chunks and capped at 16 MiB, like the traces route: a larger body (declared or streamed) is a **413** before it is buffered. More than 10,000 records, more than 1,250,000 JSON objects and arrays or 1,000,000 protobuf list items (both counted before the body is parsed or decoded, experimental), or a malformed payload, is a 400. Nothing is written in either case. Protobuf needs the `otlp` extra. | `serve/body_limits.py:read_body_capped`, `otel/genai_ingest.py:load_otlp_json`, `otel/logs_ingest.py:ingest_otlp_logs_body` |
| 5 | Each record is routed by its link key: the `novafabric.run_id` attribute (record or resource), else a valid non-zero 32-hex `traceId`, else the UTC day of the record time. | `otel/logs_ingest.py:ingest_otlp_logs` |
| 6 | For a run-linked record, the run's capsule state is *observed*: `absent` (no `capsule.yaml`), `unsealed`, or `sealed` (`.seal/` present), or `unknown` when the server has no capsule directory. The state is stamped on the record. The capsule directory is never opened for writing. | `otel/logs_ingest.py:_capsule_state`, `capsule/_manifest_write.py:is_sealed` |
| 7 | Lines are appended with one `O_APPEND` write under `flock`, to files created `0600` in directories created `0700`; symlinks are refused. Records that would push a stream past 64 MiB are rejected and counted in `partialSuccess.rejectedLogRecords`. | `otel/logs_ingest.py:_append_lines`, `_secure_dir` |

**Content digests (works today, OTLP trace ingest).** Each withheld field carries a keyed
content digest, so two records can be compared without storing their content:
`{"alg": "hmac-sha256", "key_id": "<16 hex>", "digest": "<64 uppercase hex>"}`. It is an
HMAC-SHA-256 of the value (a string as its UTF-8 bytes; anything else as sorted-key compact JSON),
with the field name as a domain, so equal bytes in two fields give different digests
(`otel/content_gate.py:ContentDigester`, `capture/content_digest.py:keyed_digest`). The hex is
uppercase because the ADR-0009 secret scan treats a bare lowercase 64-character hex string as a
credential, and the finalize scan would otherwise mask every digest. At `forensic`/`air_gapped`
the same digests are written under `otlp.content_digests` beside the stored values. The key is
one per-installation key at `$NOVAFABRIC_HOME/content-digest.key` (32 random bytes, mode
`0600`), created once on first use and never placed in a capsule, Evidence Bundle or replay
directory. It is not `NOVA_PII_PEPPER`. Because the key differs per installation, digests are per
installation: the same content gives different digests on two installations, and digests cannot
be compared across installations. `nova diff` compares them only under one `key_id`, and reports
a pair with digests from two keys, or with a missing digest, as *not comparable*
(`diff/_engine.py:compare_content_digests`). When the key cannot be read or created, ingest still
writes the capsule with content withheld; each `digest` is `null` with a fixed `reason`, the
manifest records `otlp.content_digest_unavailable`, and no unkeyed hash is written instead.
Native capture does not write these digests yet (planned).

**A digest is an equality oracle.** It hides a withheld value from a reader, but anyone who
can ingest under the same installation key (the `operate` scope) and read capsules can confirm
a guess of the original text: ingest a span carrying the guessed text in the same field and
compare the two digests. Short or predictable values are the easiest to confirm.
This is accepted for this design, and stated here so it is not mistaken for more. Digests are
per installation and cannot be compared across installations.

**When ingest stores content (works today).** When `nova serve` starts with
`NOVA_CAPTURE_LEVEL=forensic` or `air_gapped`, the app lifespan logs one WARNING that names
the level, says OTLP trace ingest will store message content, and says how to stop it (unset
`NOVA_CAPTURE_LEVEL` or set it to `standard`, then restart). Each ingest at those levels that
writes a capsule then appends one `otlp.ingest.content_stored` record to the dashboard audit
log (`serve/audit.py:append`, the same writer and record shape as other dashboard actions).
Its `args` hold the capsule id, the level, `content_fields_stored` (how many content values
were stored, counted from `otlp.content_digests`), and the model and tool call counts;
`result` is `ok`, or `error` with a fixed reason when finalization failed and left the capsule
unsealed or when the capsule write raised. The record holds no content value, digest or key
id, and no exception text. An ingest at the default level, a refused request and a payload
with no GenAI span append no record, so the audit volume follows the opt-in
(`serve/otlp_content_audit.py:record_content_stored`, `warn_if_ingest_stores_content`).
If appending that record fails with an I/O error, the server logs a WARNING
(`dashboard audit append failed for otlp.ingest.content_stored: <error type>`) and the
ingest request is not failed because of it. The failure is not counted: there is no
counter or metric for failed audit appends, so the server log is the only trace of it.

**One call reported by two nested spans (works today, OTLP trace ingest).** A framework's
instrumentation and the SDK's instrumentation under it can each emit a span for the same call.
When one model span is an ancestor of the other and both carry the same `gen_ai.response.id`,
the same outcome and token counts that do not disagree, both records are kept and one is marked
a transport record of the other (`io.novafabric.record_role`, ADR-0305), so calls, tokens and
cost count it once. The inner record counts, unless it states fewer token counts. Spans with
no response id, spans that are not nested and spans that disagree all count as separate calls
(`otel/genai_ingest.py:_link_repeated_calls`). A capsule ingested earlier is not changed.

**Capsules ingested earlier are not modified.** Changing the default rewrote, re-sealed or
deleted nothing. A capsule ingested before the content default has `capture_mode: otel-import`
and no `metadata.otlp.content` key, and may hold message content; the user guide gives a
read-only listing for them ("Seal an OTLP trace export as evidence").

## Why a sealed capsule stays byte-identical

Neither route ever writes into an existing capsule:

- Trace ingest writes records only into a new directory. The route does not accept a run ID
  to append to. A request that is sent again adds a count to the manifest of an *unsealed*
  capsule, with one `capsule.rewrite` audit entry; one that is sealed, or that a legal hold or
  a WORM lock covers, is not touched.
- Logs ingest only reads two paths in the capsule directory (`capsule.yaml` and
  `.seal/`) to decide the `capsule_state` label. Every write goes under the
  sidecar root, `$NOVAFABRIC_OTLP_LOG_DIR` (default `$NOVAFABRIC_HOME/otlp-logs`).
  If that root is inside a sealed capsule, nothing is stored: a warning is logged and
  the records are counted as rejected.

So `nova verify` on a sealed capsule gives the same answer before and after any
number of log exports for that run. Deleting or purging a run removes its
`runs/<run_id>.jsonl` from the sidecar store (**experimental**; see
[`nova capsule delete`](../cli-reference.md#nova-capsule-delete-capsule-id) for what stays).
Capsule stores that share one log store can lose records when a copied capsule is deleted. Every logs response says
`"capsule_amended": false` and
`"storage": "otlp-log-sidecar (not sealed evidence; ADR-0293)"`, and lists the
linked runs that were sealed under `sealed_runs`.

## What is stored for a log record

By default, metadata only (ADR-0009, ADR-0021 §9): times, raw severity and the
canonical `log_level`, trace and span IDs, `service.name`, the attribute *keys*,
and the body's type, UTF-8 length and keyed digest. With
`NOVAFABRIC_OTLP_LOGS_STORE_BODY=1`, the body text (up to 4,096 characters) and
string attribute values (up to 512) are also kept, after the ADR-0009 redaction
rules. Each record carries `schema: novafabric/otlp-log-record/v0`. In an attribute key,
an e-mail address, a UUID and a run of hex digits are masked as trace ingest masks them
(step 2h above; `otel/content_gate.py:without_identifiers`).

The body digest is `body.content_digest`, the same block as trace ingest's content
digests: `{"alg": "hmac-sha256", "key_id": "<16 hex>", "digest": "<64 uppercase hex>"}`,
an HMAC-SHA-256 of the body's text under the per-installation key, with the domain
`otlp.log.body` (`otel/logs_ingest.py:_shape`, `otel/content_gate.py:ContentDigester`).
Digests are per installation and can be compared only under one `key_id`. When the key
cannot be read or created, the record is still stored with `digest: null` and a fixed
`reason`, and a WARNING is logged; no unkeyed hash is written instead. Like the trace
digests, a body digest is an equality oracle for anyone who holds both the key and the
sidecar. Records written by earlier versions carry `body.sha256` (a plain SHA-256)
instead; they are not rewritten and read like any other record. A plain SHA-256 and a
keyed digest of the same body never match, so the two fields cannot be compared.

## Limits

- The sidecar is **correlation data, not evidence**. It is not signed, not
  covered by any seal, and not part of an Evidence Bundle.
- There is no `nova` command or HTTP route that reads the sidecar today. The
  Python function `otel.logs_ingest.read_log_records` reads one stream.
- Trace ingest seals its capsule only when a NovaSeal signing profile is
  configured on the server (opt-in, as for `nova capture`; since v0.105.0 —
  v0.104.0 and earlier never sealed an ingested capsule). A seal proves
  the bytes are unchanged since ingest, not that the spans were truthful: the
  `capture_level: ingested-otlp` label stays. When such a capsule is exported as spans again, every
  span says `novafabric.capture_mode: otel-import` (`otel/genai_emitter.py:emit_spans`).
- An ingested capsule is honestly lower fidelity than native capture: it
  contains the mapped part of what the spans carried, and no command line or
  process output. Which fields are copied from the export, derived from it, or
  recorded by NovaFabric is listed in the user guide, "Seal an OTLP trace
  export as evidence".

## Read next

- [The `nova serve` request path](serve-request-path.md): the scope check both routes pass
- [Sealing and verification](sealing-and-verification.md)
- [User guide: OTLP ingest](../user-guide.md) and the [API reference](../api-reference.md)
