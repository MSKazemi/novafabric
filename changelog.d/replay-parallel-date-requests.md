---
section: Fixed
---

- **Mocked replay now reports parallel model calls whose replies were swapped.** A reply is served
  by the position at which its call finished at capture, so parallel calls could get each other's
  replies, and requests differing only in a date were noted as `request changed: time values only`.
  Now it is the divergence `model_request_mismatch`, with the `served_call_identity` check `null`
  (under `--allow-request-changes`, the check alone), when a sent request differs from the recorded
  one and either is exactly that of another recorded call with a different reply whose call finished
  in the other order than made, or calls were sent each other's recorded requests. When every date
  moved, parallel calls that differ only in dates, finished in another order than made and were
  answered differently are not called unequal, but the check is `null` and the verdict is not
  `faithful`. A loop run on a later day is not affected. Not detected: calls that finished in the
  order they were made and are made in another order with every date moved, an id that differs on
  every run, a moved date that makes a request read like the record it is given, and calls that sent
  the same model and messages.
