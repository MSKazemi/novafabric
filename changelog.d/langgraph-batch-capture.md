---
section: Fixed
---

- **A LangGraph graph wrapped with `wrap` now writes a capsule for `batch`, `abatch`,
  `batch_as_completed`, `abatch_as_completed` and `astream_events` (`v1` / `v2`).** Before, these calls
  were not captured. Each call writes one capsule; `astream_events(version="v3")` is still not captured.
