---
section: Added
---

- **A correlation receipt says which capsules belong to which Langfuse traces (experimental).**
  `novafabric.interop.langfuse_correlate.correlate_traces` compares capsules with what was read of
  traces and reports each as `linked`, `partial`, `ambiguous`, `orphaned` or `pending`. It writes
  nothing. An OTLP import keeps the source's trace ids only when asked to
  (`write_ingest_capsule_finalized(..., keep_trace_ids=True)`); by default it keeps none, as before.
