---
section: Fixed
---

- **A cancelled OpenAI Agents SDK run is no longer recorded as `success`.** A run stopped by a timeout or
  `result.cancel()` is `partial`, with `metadata.partial_reason: cancelled`.
- **The LangGraph adapter no longer makes a graph call fail when its state cannot be digested** (for
  example, an object whose `repr()` raises). The state transitions from that point are not recorded and
  the loss is counted in `capture-health.json`.
- **`haystack.AsyncPipeline.run_async_generator` now writes a capsule** when the pipeline is wrapped with
  `wrap_pipeline`; before, a run driven through it was not captured.
