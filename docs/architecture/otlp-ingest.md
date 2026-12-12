# OTLP ingest: traces and logs

[Architecture, as built](README.md) › OTLP ingest

> Verified against code on 2026-11-27; step 2a (OTLP content defaults) added 2026-12-12.

`nova serve` accepts OpenTelemetry data on two routes, and they put it in two
different places:

| Route | What it accepts | Where it goes | Status |
|---|---|---|---|
| `POST /api/otlp/v1/traces` | `ExportTraceServiceRequest`, OTLP/HTTP JSON or protobuf | A **new** Run Capsule per export | experimental |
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
    A -->|traces| G["genai_ingest<br/>≤16 MiB · keep gen_ai.* spans"]
    G -->|"≥1 GenAI span"| C["NEW capsule<br/>capsules/&lt;new ULID&gt;/"]
    G -->|"no GenAI span"| N["no capsule written"]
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
| 2 | Spans that carry at least one `gen_ai.*` attribute become model and tool calls. Every other span is counted as skipped, never guessed at. If no GenAI span is present, the response says so and **no capsule is written**. | `otel/genai_ingest.py:ingest_otlp_json`, `ingest_otlp_protobuf` |
| 2a | OTLP content defaults: by default, OTLP ingest keeps span structure and withholds message content. Message content, tool arguments and results, the status message and unknown non-numeric values are replaced by their shape under `otlp.content_withheld`, before any record is written. The server's `NOVA_CAPTURE_LEVEL=forensic` (or `air_gapped`) stores them; the level is read per request, and no request can raise it. The manifest says which in `metadata.otlp.content` (`structure` or `full`); the response carries `content` and `content_fields_withheld`. | `otel/content_gate.py:resolve_content_mode`, `summarize`, `keeps_value` |
| 3 | `write_ingest_capsule_finalized` (which the route calls; `write_ingest_capsule` is a thin wrapper over it) writes a new capsule under a fresh ULID with the native `CapsuleWriter`, environment lock and replay policy. The manifest records `capture_mode: otel-import` and `metadata.capture_level: ingested-otlp`. The capsule then finalizes through the same path as `nova capture` (since v0.105.0): secret scan, manifest redaction, `lineage.jsonl`, residual pass, `evidence_digests`, manifest gate, and a seal **only when a signing profile exists**. The response says `"sealed": true/false`. A finalization failure keeps every ingested record, leaves the capsule unsealed, records the redacted reason in `metadata.finalization_error`, and returns it as `finalization_error` (still a 200). | `otel/genai_ingest.py:write_ingest_capsule_finalized`, `capture/finalize.py:finalize_in_process_capsule` |
| 4 | The exporter POSTs a logs export. The body is read in chunks and capped at 16 MiB, like the traces route: a larger body (declared or streamed) is a **413** before it is buffered. More than 10,000 records, or a malformed payload, is a 400. Nothing is written in either case. Protobuf needs the `otlp` extra. | `serve/body_limits.py:read_body_capped`, `otel/logs_ingest.py:ingest_otlp_logs_body` |
| 5 | Each record is routed by its link key: the `novafabric.run_id` attribute (record or resource), else a valid non-zero 32-hex `traceId`, else the UTC day of the record time. | `otel/logs_ingest.py:ingest_otlp_logs` |
| 6 | For a run-linked record, the run's capsule state is *observed*: `absent` (no `capsule.yaml`), `unsealed`, or `sealed` (`.seal/` present), or `unknown` when the server has no capsule directory. The state is stamped on the record. The capsule directory is never opened for writing. | `otel/logs_ingest.py:_capsule_state`, `capsule/_manifest_write.py:is_sealed` |
| 7 | Lines are appended with one `O_APPEND` write under `flock`, to files created `0600` in directories created `0700`; symlinks are refused. Records that would push a stream past 64 MiB are rejected and counted in `partialSuccess.rejectedLogRecords`. | `otel/logs_ingest.py:_append_lines`, `_secure_dir` |

## Why a sealed capsule stays byte-identical

Neither route ever writes into an existing capsule:

- Trace ingest always creates a new directory. The route does not accept a run ID
  to append to.
- Logs ingest only reads two paths in the capsule directory (`capsule.yaml` and
  `.seal/`) to decide the `capsule_state` label. Every write goes under the
  sidecar root, `$NOVAFABRIC_OTLP_LOG_DIR` (default `$NOVAFABRIC_HOME/otlp-logs`).

So `nova verify` on a sealed capsule gives the same answer before and after any
number of log exports for that run. Every logs response says
`"capsule_amended": false` and
`"storage": "otlp-log-sidecar (not sealed evidence; ADR-0293)"`, and lists the
linked runs that were sealed under `sealed_runs`.

## What is stored for a log record

By default, metadata only (ADR-0009, ADR-0021 §9): times, raw severity and the
canonical `log_level`, trace and span IDs, `service.name`, the attribute *keys*,
and the body's type, UTF-8 length and SHA-256. With
`NOVAFABRIC_OTLP_LOGS_STORE_BODY=1`, the body text (up to 4,096 characters) and
string attribute values (up to 512) are also kept, after the ADR-0009 redaction
rules. Each record carries `schema: novafabric/otlp-log-record/v0`.

## Limits

- The sidecar is **correlation data, not evidence**. It is not signed, not
  covered by any seal, and not part of an Evidence Bundle.
- There is no `nova` command or HTTP route that reads the sidecar today. The
  Python function `otel.logs_ingest.read_log_records` reads one stream.
- Trace ingest seals its capsule only when a NovaSeal signing profile is
  configured on the server (opt-in, as for `nova capture`; since v0.105.0 —
  v0.104.0 and earlier never sealed an ingested capsule). A seal proves
  the bytes are unchanged since ingest, not that the spans were truthful: the
  `capture_level: ingested-otlp` label stays.
- An ingested capsule is honestly lower fidelity than native capture: it
  contains the mapped part of what the spans carried, and no command line or
  process output. Which fields are copied from the export, derived from it, or
  recorded by NovaFabric is listed in the user guide, "Seal an OTLP trace
  export as evidence".

## Read next

- [The `nova serve` request path](serve-request-path.md): the scope check both routes pass
- [Sealing and verification](sealing-and-verification.md)
- [User guide: OTLP ingest](../user-guide.md) and the [API reference](../api-reference.md)
