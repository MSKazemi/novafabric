---
section: Fixed
---

- **A `partial` run or model call no longer comes back as `success` after an OTLP export and
  import.** `--emit-otel-genai` marks such a span with `novafabric.outcome: partial`, and ingest
  honours it. Span files written by earlier versions do not carry the mark.
