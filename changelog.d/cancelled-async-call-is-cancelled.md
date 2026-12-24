---
section: Fixed
---

- **Cancelling an async `httpx` call under capture cancels it.** A call cancelled, or timed out by
  `asyncio.wait_for` or `asyncio.timeout`, while it was connecting often raised `ValueError` ("second
  argument (exceptions) must be a non-empty sequence") in the workload instead of `CancelledError` or
  `TimeoutError`: the capture guard around the call made `anyio` take the cancellation for its own.
