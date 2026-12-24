---
section: Changed
---

- **Behaviour change: `nova replay` no longer sends a model request it has no recorded answer for**
  (experimental). A `mocked` or `intervention` replay now refuses it before it leaves the process
  and fails with the divergence `unrecorded_model_call`; before, the request was sent, and the
  replay could end `status: success`, exit 0. This covers a `POST` through `httpx`, `aiohttp`,
  `urllib3` or `requests` to a known model path on any host, or to a host of a recorded model call.
  **To send such calls as before, add `--permissive`**: each one is printed and counted. The live
  calls replay still cannot see are listed under [replay
  modes](docs/architecture/replay-modes.md#the-mocked-replay-contract-adr-0300-adr-0304).
- **`nova diagnose` confirms less** (experimental). An intervention is inconclusive when a model
  call was refused or sent live, when there were more model calls than were recorded, when the
  recorded call had failed and replay had nothing to serve, or when the re-run opened a live
  connection or a child process that was not observed.
