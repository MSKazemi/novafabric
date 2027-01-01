---
section: Changed
---

- Behaviour change: replay no longer re-runs a Bedrock Agents Classic capsule, which called the
  deployed agent again. Mocked replay refuses it (`CapsuleNotReplayable`) and intervention
  replay emits its streams without re-running, also for capsules written by earlier versions.
- Behaviour change: in a replayed program, a `wrap_client` client now sends only known reads
  (`get_…`, `list_…`, `retrieve` and the like, listed in the code), and the replay output names
  each. Every other call raises `ReplayUnsupportedSurfaceError`, also under `--permissive`:
  agent, flow and code runs, payments, memory and session changes, model generation
  (`retrieve_and_generate`, `rerank`), calls that hand out a key or token, and any operation
  the list does not know. A `boto3` client used without `wrap_client` is not covered.
