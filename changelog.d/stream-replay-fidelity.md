---
section: Fixed
---

- **A mocked replay of a streamed call no longer reads `faithful` when it serves something
  else than was recorded.** Replay merged the content deltas into one and re-serialised
  tool-call argument strings. Capture now records where each stream was cut and how its
  argument strings were written (no content), replay serves the same pieces for OpenAI Chat
  Completions, the Responses API and Anthropic Messages, and the new `stream_bytes` fidelity
  check reports any stream it cannot reproduce (`diverged`). A capsule captured by an earlier
  version that holds streamed calls now replays as `not_compared`, so `--require-faithful`
  exits `4` for it: capture the run again.
