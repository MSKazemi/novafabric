---
section: Changed
---

- Behaviour change: replay no longer re-runs a Bedrock Agents Classic capsule, which called the
  deployed agent again. Mocked replay refuses it (`CapsuleNotReplayable`) and intervention
  replay emits its streams without re-running, also for capsules written by earlier versions.
  In a replayed program, `invoke_agent()` and `invoke_agent_runtime()` on a client from
  `wrap_client` raise `ReplayUnsupportedSurfaceError`, also under `--permissive`. A `boto3`
  client used without `wrap_client`, and its other operations, are not covered.
