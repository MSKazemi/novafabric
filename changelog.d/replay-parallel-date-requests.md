---
section: Fixed
---

- **Mocked replay no longer reports parallel model calls as `faithful` when they may have got each
  other's replies.** Among calls in flight together, a sent request that equals another recorded request which was
  answered differently is now the divergence `model_request_mismatch` instead of
  `request changed: time values only`, so such a replay ends `failure`; the reply served is still the
  one at the call's position. When the calls were in flight together with different answers and
  cannot be told apart (every date or time moved, also when the calls sent the same text; the same
  messages with different tools; or any changed request under `--allow-request-changes`), the
  `served_call_identity` check is `null` and the verdict is not `faithful`. Calls made one after
  another are not affected, and a prompt that holds the current time still replays with the
  time-values note.
