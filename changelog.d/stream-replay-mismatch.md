---
section: Fixed
---

- **A mocked replay no longer serves a stream where the recorded call returned a response, or
  the reverse, without saying so.** It is the divergence `stream_mismatch`: the call is
  refused (under `--permissive` it is served as asked) and the replay reads `diverged`.
  Capture now records that a response was not a stream; a record made before that is served
  as asked and, when asked to stream, reads `not_compared`.
