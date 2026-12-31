# Langfuse import (observations API)

**Status: experimental.** Python API only; there is no `nova` command for it. It is tested against
offline fixtures and, on 2026-12-30, against a self-hosted Langfuse 4.104.0 (the `import` check of
[the live script](../../integrations/langfuse/README.md)). Langfuse Cloud, other versions, and a
real server's rate limit and errors were not tried. The request and reply shapes
follow `GET /api/public/v2/observations` in Langfuse's
[published OpenAPI description](https://cloud.langfuse.com/generated/api/openapi.yml) as read on
2026-12-23.

Read the call metadata of one Langfuse trace and write it as a Run Capsule, through the same
importer as [OTLP ingest](../architecture/otlp-ingest.md). Only `GET` requests are sent, and only
when you call it: no setting or environment variable turns it on.

```python
import os
from pathlib import Path

from novafabric.interop.langfuse_import import map_observations, read_observations
from novafabric.otel.genai_ingest import write_ingest_capsule_finalized

read = read_observations(
    "https://cloud.langfuse.com",
    allowed_hosts=["cloud.langfuse.com"],
    public_key=os.environ["LANGFUSE_PUBLIC_KEY"],
    secret_key=os.environ["LANGFUSE_SECRET_KEY"],
    trace_id=os.environ["LANGFUSE_TRACE_ID"],
)
print(read.complete, read.incomplete, len(read.observations))

result = map_observations(read)
capsule_dir, finalized = write_ingest_capsule_finalized(result, Path("capsules"))
print(capsule_dir, result.status_reasons, finalized.sealed)
```

## What is read

The request asks for the field groups `core`, `basic`, `model` and `usage`, never `io` or
`metadata`. From each observation these are kept: id, parent id, type, name, level, start and end
time, model, and the `input` and `output` token counts. Everything else in a reply is dropped,
including inputs, outputs, status messages, metadata, and user and session ids. **Names are still
your data:** an observation name that describes a customer or a project can reach the capsule.

| Langfuse type | In the capsule |
|---|---|
| `GENERATION` | A model call (`chat`) |
| `EMBEDDING` | A model call (`embeddings`) |
| `TOOL` | A tool call, named by the observation |
| `AGENT` | The agent name in the manifest metadata |
| `GUARDRAIL` | A guardrail record with outcome `error`: Langfuse states no verdict, so the run is `partial` |
| Any other type | No record. It is counted, and its level, end time and parent still affect the run status |

`level: ERROR` makes the record an error. A missing or unknown level, or a missing or unreadable
end time, makes the outcome unknown (an `EVENT` has no end time by design, and that is not
counted). A parent that is not among the observations read adds `parent_span_missing`. The other
[OTLP ingest status rules](../user-guide.md#seal-an-otlp-trace-export-as-evidence-experimental)
apply too. No provider is recorded, because an observation does not name one.

## Limits and incomplete reads

A page may be empty and still have a cursor, so pages are followed until the reply has none.
Langfuse can still be receiving a trace: **a read that reached the end is not proof that the trace
is whole.**

`ReadLimits` bounds one read. The defaults are 100 pages of 100, 10,000 observations, 16 MiB of
replies, 60 seconds, and 10 seconds for each network step. The 60 seconds cover the whole read
from after the host name is looked up: a reply that arrives a little at a time, in its headers or
its body, or that keeps sending informational (`103`) replies, is cut off at the limit. The name
lookup itself is not bounded. With your own `transport=`, the limit is checked only before each
request and as reply bytes arrive.

Reaching a limit returns what was read, with `complete` false. The codes are also written to
`metadata.otlp.status_reasons`, and the run is `partial`:

| Code | Meaning |
|---|---|
| `langfuse_page_limit`, `langfuse_item_limit`, `langfuse_byte_limit`, `langfuse_time_limit` | That limit was reached |
| `langfuse_cursor_repeated` | The server sent a cursor it had sent before |
| `langfuse_conflicting_duplicate` | One observation id came twice with different values; the first is kept. An identical repeat is only counted, in `duplicates` |

Anything else raises `LangfuseImportError` and returns nothing, even after earlier pages were
read. Nothing is retried. Its `code` is one of `unsafe_url`, `unsafe_host`, `auth_refused`,
`not_found` (also what a server without this API answers), `rate_limited`, `http_status`,
`transport_error`, `invalid_response`, `trace_mismatch`, `project_mismatch` or, from
`map_observations`, `no_observations`. Pass `project_id=` to require a project.

## Where it connects

You name the hosts that may receive the keys. `allowed_hosts` is required, holds host names without
a port (an internationalised name in its `xn--` form), and must list `localhost` too if that is
where you read from. A host that is not listed is refused with `unsafe_host` before it is looked up.

The URL must be `https`, or `http` to this machine, without credentials or a query. The host name
is resolved once, every address must be public (a loopback name must give loopback addresses), and
the connection goes to a checked address under the original name, against which the certificate is
checked. For a self-hosted server on a private network, pass `allow_private_host=True`; link-local
and cloud metadata addresses stay refused. Redirects are not followed, and proxy variables,
`.netrc` and `SSL_CERT_FILE` are not read, so a server that needs a proxy or a private certificate
authority is not supported yet.

## Not covered

- Scores, blob-storage exports, and reading several traces or a time range in one call.
- Costs, prompt references and model parameters.
- Provenance in the capsule. It records `capture_mode: otel-import` and names the reader in
  `metadata.otlp.producers` (`novafabric-langfuse-import`; `producer_support` is `unidentified`,
  because a reply does not state the server's version), but not the server, project, trace id or
  observation ids. Keep those yourself if you need them; a trace id of the W3C shape is kept
  when you write the capsule with `keep_trace_ids=True`
  ([correlation receipt](langfuse.md#correlation-receipt)).

A seal shows the capsule was not changed after import. It does not show that Langfuse's data was
true or complete.
