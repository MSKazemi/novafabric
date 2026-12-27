---
section: Fixed
---

- **OpenAI Agents adapter: a run that raised is no longer recorded as `success`.** A
  `ModelBehaviorError` (a call to an unknown tool, output that does not parse) or your own exception
  inside `with trace(...)` now gives `status: failure`, also when you catch the run's exception inside
  your own trace. A cancelled or abandoned run stays `partial`.
- **Google ADK adapter: a run you stop reading is no longer recorded as `success`.** After `break`,
  an exception in the loop body or `aclose()`, the capsule is `partial` (`partial_reason: abandoned`),
  or `failure` when an agent had reported an error. Stopping at the final answer of an `LlmAgent` that
  has only `LlmAgent` around it is still `success`.
- **Google ADK adapter: a run cancelled by `asyncio.timeout` in your own task is closed at once.** Its
  capsule is written (`partial`, `partial_reason: cancelled`) and the capture hooks are released before
  your code goes on; before, the run stayed open and later HTTP calls were recorded in it.
- **Google ADK adapter: ADK's own abort event no longer makes a cancelled run a `failure`.** A run
  stopped with `abort_signal`, or cancelled after a transfer to another agent, is `partial`.
