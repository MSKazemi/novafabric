---
section: Changed
---

- Behaviour change: replay no longer calls a remote agent over A2A or through LangGraph's
  `RemoteGraph`. Before, a re-run sent the request again. Mocked replay now refuses an A2A
  capsule (`CapsuleNotReplayable`) and intervention replay emits its streams without
  re-running, also for capsules written by earlier versions. In a replayed program, every
  operation of an A2A SDK `BaseClient`, reads included, and every server request of a
  `RemoteGraph` raise `ReplayUnsupportedSurfaceError`, also under `--permissive`. An A2A
  transport or the LangGraph SDK client used directly is not covered.
