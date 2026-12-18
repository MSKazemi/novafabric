---
section: Fixed
---

- **A mocked replay no longer calls a run faithful when it made a model call the capture never
  recorded** (experimental). A workload that made every recorded call and then one more `POST` below
  the SDK to the same model host (through an `httpx.MockTransport`, a delegating transport or a
  loopback server, so no socket past loopback was opened and the outcome did not change) replayed as
  `status: success`, `model_calls_live: 0` and `fidelity.verdict: faithful`. Such a request, if no seam
  served it from the capsule and it is not a metadata request, is now counted in
  `replay_contract.model_calls_live`, so the verdict is not `faithful` and
  `nova replay --require-faithful` exits `4`. A strict replay also records the new divergence
  `unrecorded_model_call` and fails (exit `1`); `--permissive` counts it only. The request is not
  refused, so the workload runs as before. Limits: counted are requests to a host named by a recorded
  call, or to a host of a provider the capsule recorded; not counted are an Anthropic client with a
  custom `base_url` or a loopback host, clients that bypass `httpx` (`requests`, `urllib3`,
  `aiohttp`), and `GET` requests; an in-process stand-in cannot be seen. See
  [replay modes](docs/architecture/replay-modes.md).
