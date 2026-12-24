---
section: Fixed
---

- **Parallel tool calls that a gateway streams without an `index` are recorded as separate calls by the OpenAI SDK hook
  too.** They were merged into one call, with the arguments of both, and a mocked replay served that one. The rule is the
  one `nova api-proxy` uses: a new call `id` starts a new call. Capsules already written are not changed.
