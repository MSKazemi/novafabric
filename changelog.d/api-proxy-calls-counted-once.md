---
section: Fixed
---

- **A call through `nova api-proxy` is counted once.** Inside `nova capture`, a captured client
  and the proxy both record it, which doubled the call, token and cost figures and made a strict
  mocked replay fail. The proxy's record is now a transport record of the client's when both
  hold the same reply. A strict replay now also refuses, before running anything, an OpenAI or
  Anthropic call that only the proxy recorded, which it could never serve. The rule is applied when a capsule is read, so the call, token and cost figures of capsules already on disk can drop, to half where both recorded every call.
