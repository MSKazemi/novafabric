---
section: Fixed
---

- **OTLP trace ingest no longer counts a repeated span twice, and shows what it cannot be sure of**
  (experimental). A span sent again unchanged in one request doubled its tokens and cost; it is now
  one call, and `otlp.spans_repeated` says how many copies were left out. When one capsule holds
  several traces, every call names its own trace's span as parent and `otlp.trace_count` gives the
  number. `otlp.producer_support` says whether the exporter's version was tested against this
  mapping.
