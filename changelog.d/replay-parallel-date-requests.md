---
section: Fixed
---

- **Mocked replay no longer reports parallel model calls that differ only in a date as `faithful` when
  they got each other's replies.** A sent request that equals another recorded request is now the
  divergence `model_request_mismatch` instead of `request changed: time values only`, so such a replay
  ends `failure`; the reply served is still the one at the call's position. When every date moved and
  the recorded calls were in flight together with different answers, the `served_call_identity` check
  is `null` and the verdict is `not_compared`. A prompt that holds the current time still replays with
  the time-values note.
