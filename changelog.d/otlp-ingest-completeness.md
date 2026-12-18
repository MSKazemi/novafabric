---
section: Fixed
---

- **An OTLP trace import is also `partial` when the export shows a gap or a mixture.**
  `metadata.otlp.status_reasons` now also names a missing parent span, a requested tool call that
  no tool span reports, a repeated span id, more than one trace or session in one export, a span
  that ends before it starts and a status code OTLP does not define. A collector that batches
  unrelated traces into one request therefore gives a `partial` run. OpenInference `GUARDRAIL`
  spans are no longer recorded as chat model calls.
