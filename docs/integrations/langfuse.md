# Langfuse export (OTLP/HTTP)

**Status: experimental.** Python API only; there is no `nova` command for it. It has been tested
against a local fake receiver only, **not against a running Langfuse**.

Send the call metadata of one Run Capsule to an OTLP/HTTP JSON traces endpoint, so a run captured
by NovaFabric can also be seen in Langfuse. Nothing is sent unless you call it: there is no
setting or environment variable that turns it on.

```python
import os

from novafabric.interop.otlp_export import build_trace_request, export_capsule

capsule = "path/to/capsule"

# Look at exactly what would be sent. No network.
request = build_trace_request(capsule)

result = export_capsule(
    capsule,
    "https://cloud.langfuse.com/api/public/otel/v1/traces",  # the full URL; nothing is appended
    headers={
        "Authorization": f"Bearer {os.environ['LANGFUSE_SECRET_KEY']}",
        "langfuse-project-id": os.environ["LANGFUSE_PROJECT_ID"],
        "x-langfuse-ingestion-version": "4",
    },
)
print(result.status, result.spans_sent)
```

The endpoint and headers above follow Langfuse's
[OpenTelemetry guide](https://langfuse.com/integrations/native/opentelemetry) as read on
2026-12-22. Check it for your region and version. The exporter adds no authentication of its own;
it sends the headers you pass.

Do not point it at a project that already receives the same run from Langfuse's own
instrumentation, or each call appears twice.

## What leaves the machine

One trace: a root `invoke_agent` span, one span per recorded model call and one per tool call.

Sent: provider, operation, model names, agent name, run id, tool names, token counts, finish
reasons, severity, recorded outcome, start and end times, span ids, and the NovaFabric version,
mapping version and convention maturity labels.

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

Each call sends one request. Nothing is retried, queued or written to disk.

| `status` | Meaning |
|---|---|
| `accepted` | The endpoint answered 200 with an OTLP reply. This does not show what it stored. |
| `partial` | It rejected some spans; see `rejected_spans`. Do not resend the request. |
| `retryable` | HTTP 429, 502, 503 or 504. You may send it again later. |
| `rejected` | Any other HTTP status, including 401, 500 and redirects. |
| `unreachable` | No connection was made. |
| `unconfirmed` | Sent, or partly sent, with no usable answer. It may or may not have arrived. |

An unusable capsule, endpoint or header, or a request over 10,000 spans or 4 MiB, raises
`OtlpExportError` before anything is sent. The timeout (`timeout_s`, 10 s by default) applies to
each network step, not to the whole call.
