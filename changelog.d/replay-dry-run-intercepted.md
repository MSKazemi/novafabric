---
section: Fixed
---

- **`nova replay --dry-run` no longer prints `[LIVE]` for a model call that replay answers
  itself.** A call recorded by the OpenAI or Anthropic SDK hooks whose reply cannot be served is
  listed as `[intercepted, not served (no network)]` when replay is sure it stays off the
  network. A call that would be sent, or one the capsule leaves in doubt, is still `[LIVE]`.
- **The strict replay refusal now says when content was withheld.** For a record whose content
  the capsule does not store (a minimized record, an internal, experimental format), the
  `ModelSurfaceNotServable` message states that the content was withheld and that nothing ran
  live.
