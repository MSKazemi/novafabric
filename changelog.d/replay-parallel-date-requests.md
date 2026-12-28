---
section: Fixed
---

- **Mocked replay now reports parallel model calls whose replies were swapped.** A reply is served
  by the position at which its call finished at capture, so parallel calls could get each other's
  replies, and requests differing only in a date were noted as `request changed: time values only`.
  Now, when a sent request differs from the recorded one, is exactly that of another recorded call,
  the two calls finished in the other order than they were made and their replies differ, it is the
  divergence `model_request_mismatch` and the `served_call_identity` check is `null` (under
  `--allow-request-changes`, the check alone). Calls that finish in the order they were made are not
  affected, however they overlap. Not detected: swaps where no sent request is exactly another
  recorded call's (for example, every date or time moved, or an id that differs on every run), a
  moved date that makes a request read like the record it is given, calls that sent the same model
  and messages, and calls the replayed program makes in another order than they finished.
