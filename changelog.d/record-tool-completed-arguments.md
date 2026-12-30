---
section: Fixed
---

- A `record.tool` call whose arguments are completed by a decorator under it was not recorded, so
  a call denied by `hold=` left no trace. It is now recorded, and marked not servable by replay
  because what the function was really given is not known. When such a call
  through a decorator ends in `TypeError`, the record says that it is unknown whether the body ran,
  and a mocked replay reports it as unconsumed. A wrong call of a function that nothing wraps is
  not recorded, as before.
- A `record.tool` function that is not `async` but returns a coroutine, an `asyncio` future or a thread-pool future was recorded as
  `success` before anything had run. It is now recorded when that has been awaited or has finished.
