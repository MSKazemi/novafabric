---
section: Fixed
---

- **OTLP trace ingest no longer counts a repeated span twice, and shows what it cannot be sure of**
  (experimental). A span sent again unchanged in one request was a second call, so its tokens and
  cost doubled and the run was marked `partial`. It is now one call, and `otlp.spans_repeated` in the
  manifest metadata says how many copies were left out. Different spans with one id are still all
  kept, with `duplicate_span_id`; they now share a parent span in `trace.jsonl`, and the server logs
  a warning. When one capsule holds several traces, `trace.jsonl` has a span with its own times for
  each, every call names its trace's span as parent, and `otlp.trace_count` gives the number; before,
  the calls of two runs could not be told apart. `otlp.producers` and `otlp.producer_support`
  (`tested`, `untested`, `unidentified`) say whether the exporter's version was tested against this
  mapping. An export that is sent again as a new request is still a second capsule.
