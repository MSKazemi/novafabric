---
section: Fixed
---
- `record.tool`: a function that returns a coroutine now leaves a record when that coroutine is
  cancelled, and marks the capsule incomplete when the coroutine is never awaited or is awaited after
  the capture has ended. A returned asyncio task or future whose exception nobody reads is reported by
  asyncio under capture as it is without it.
