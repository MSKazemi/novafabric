---
section: Fixed
---
- Bedrock Agents adapter: closing the `completion` stream of a wrapped `invoke_agent` after reading part of it
  now closes the service's HTTP stream too, as it does without the wrapper. When the call is captured, `completion` is now an iterator with `close()` and no longer a generator, so it has no `send` or `throw`.
