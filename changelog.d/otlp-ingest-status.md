---
section: Fixed
---

- **An OTLP trace import no longer records a failed or unfinished span as `success`.** A call
  whose span has no end time is `partial` (model) or `error` (tool) with
  `error.type: OTLPOutcomeUnknown`, and a span with an `error.type` attribute is `error`. The run
  is `partial`, with `metadata.otlp.status_reasons`, when any span in the export failed or has no
  end time, including agent spans and spans that are not recorded. Capsules imported earlier are
  not rewritten.
