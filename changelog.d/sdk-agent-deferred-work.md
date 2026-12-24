---
section: Fixed
---

- **`@agent` no longer records `success` before the work has run.** A function that returns a coroutine
  (an `async def` under a plain decorator, or an object with an async `__call__`) is now captured until
  it is awaited, so its calls are recorded and a failure is a `failure`.
- **A generator `@agent` no longer leaves its OpenTelemetry span current in your code.** The caller's
  spans were parented under it while the generator was suspended, and two interleaved generators left
  an ended span current.
