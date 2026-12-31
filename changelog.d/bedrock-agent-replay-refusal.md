---
section: Changed
---

- Behaviour change: mocked and intervention replay no longer invoke a deployed Amazon Bedrock
  agent. A Bedrock Agents Classic capsule is now refused (`CapsuleNotReplayable`), also one
  written by an earlier version that mocked replay could re-run by calling the agent again. In a
  replayed program, `invoke_agent()` and `invoke_agent_runtime()` on a client from
  `wrap_client` raise `ReplayUnsupportedSurfaceError`, also under `--permissive`. A `boto3`
  client used without `wrap_client` is not covered.
