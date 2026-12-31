---
section: Changed
---

- Behaviour change: replay no longer re-runs a Bedrock Agents Classic capsule, which called the
  deployed agent again. Mocked replay refuses it (`CapsuleNotReplayable`) and intervention
  replay emits its streams without re-running, also for capsules written by earlier versions.
  In a replayed program, `invoke_agent()`, `invoke_agent_runtime()` and the other operations of
  a `wrap_client` client that run an agent, a flow or code (`invoke_inline_agent`,
  `invoke_flow`, `start_flow_execution`, `invoke_harness`, `invoke_agent_runtime_command`,
  `invoke_code_interpreter`, `invoke_browser`) raise `ReplayUnsupportedSurfaceError`, also under
  `--permissive`. The other operations of a wrapped client, such as memory, session and payment
  operations, still reach the service, and the replay output names each one. A `boto3` client
  used without `wrap_client` is not covered.
