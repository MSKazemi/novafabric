---
section: Fixed
---

- **A LangGraph graph wrapped with `wrap` now writes a capsule for `batch`, `abatch`,
  `batch_as_completed`, `abatch_as_completed` and `astream_events` (`v1`, `v2` and `v3`).** Before,
  these calls were not captured. Each call writes one capsule. `v3` relies on a private LangGraph
  method: without it, or on a `with_retry` / `with_fallbacks` wrapper, a `v3` call passes through
  uncaptured.
