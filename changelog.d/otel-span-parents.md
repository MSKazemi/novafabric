---
section: Fixed
---

- **OTel GenAI span export keeps the recorded parent links.** `--emit-otel-genai` and the OTLP export
  put every call directly under the root span. A call whose `parent_span_id` names a span in
  `trace.jsonl` (for example a smolagents step) now hangs under it, and that span is exported too.
  OTLP ingest still does not keep parent links.
