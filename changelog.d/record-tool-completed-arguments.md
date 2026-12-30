---
section: Fixed
---

- A `record.tool` call whose arguments are completed by a decorator under it was not recorded, so
  a call denied by `hold=` left no trace. It is now recorded, and marked not servable by replay
  because what the function was really given is not known. A call that
  does not fit the signature and ends in `TypeError` is recorded as well, saying that it is unknown
  whether the body ran; a mocked replay reports that record as unconsumed.
- A `record.tool` function that is not `async` but returns a coroutine or a future was recorded as
  `success` before anything had run. It is now recorded when that has been awaited or has finished.
