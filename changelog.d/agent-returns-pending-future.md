---
section: Fixed
---
- **`@agent` says when a capsule was written before the returned work finished.** A plain
  function that returns a pending `asyncio` Task or Future still has its capsule written at
  return, and what the caller receives is unchanged, but `metadata.wire_capture` now reads
  `scoped-truncated`. Its status is still that of the return itself.
