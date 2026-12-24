---
section: Fixed
---

- **An A2A call whose task has not completed is no longer recorded as `success`.** A
  `send_message` that returned a submitted, working or unspecified task is now `status:
  partial` with `metadata.partial_reason: no_final_response`, and a task waiting for input
  or authorisation is `partial` with `interrupted`, streaming or not. Like every `partial`
  run, such a run is exported to OpenLineage as `FAIL` and grouped with failed runs in the
  dashboard, even when the remote task is only still running. Existing capsules are not
  changed.
