---
section: Fixed
---

- **Parallel tool calls that a gateway streams without an `index` are recorded as separate calls by the OpenAI SDK hook
  too.** They were merged into one call, with the arguments of both, and a mocked replay served that one. The rule is the
  one `nova api-proxy` uses: a new call `id` starts a new call. In both, an `id` that comes only in a later piece now
  belongs to the call it completes, and an empty `id` in a later piece no longer erases the one `nova api-proxy` had read.
  Capsules already written are not changed.
