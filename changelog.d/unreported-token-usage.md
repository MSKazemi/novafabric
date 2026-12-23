---
section: Fixed
---

- **A token count the provider did not send is no longer passed on as a measured `0`.**
  `gen_ai.usage.*` is required in a model-call record, so it still reads `0` after a 429,
  a 500 or a cut reply. The capsule viewer, the `nova query` index, the OTel GenAI and
  OTLP export, the spool events and the AIBOM now treat such a `0` as unknown, and so
  does a `0` beside a real count (a call with output but no input count is now unpriced).
  The AIBOM counts those calls in `nova:model_calls_without_tokens`, and the dashboard
  cost tab says when its token totals are lower bounds. The capsule format is unchanged.
