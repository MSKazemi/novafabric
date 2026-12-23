---
section: Fixed
---

- **A model call the workload gave up on is no longer missing from the capsule.** An OpenAI or
  Anthropic `create` call (or `messages.stream()`) that was cancelled (`asyncio.CancelledError`,
  including a `wait_for` timeout) or interrupted with Ctrl-C is recorded with `status: error`.
  An OpenAI `.stream()` helper (chat completions or Responses) left before its end is recorded
  with what it delivered and `io.novafabric.stream_complete: false`. Mocked replay cannot raise
  a recorded cancellation again and refuses that call.
