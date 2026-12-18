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
  refused, so the workload runs as before. Hosts are compared exactly (`host:port`, case, a trailing
  dot and punycode normalised), never as a substring of the URL; the rule is per host, so any `POST` to
  such a host counts (an Ollama `/api/pull` too) except metadata and control-plane requests. Limits:
  counted are requests to a host named by a recorded call, or to a host of a provider the capsule
  recorded; not counted are an Anthropic client with a custom `base_url` or a loopback host the
  capsule did not record, clients that bypass `httpx` (`requests`, `urllib3`, `aiohttp`), `GET`
  requests, and a redirect from an unrecorded first hop; an in-process stand-in cannot be seen. See
  [replay modes](docs/architecture/replay-modes.md).
- **A replay whose event log lost a line is no longer read as complete** (experimental). The replayed
  process writes what replay did to an event log and swallowed a failed write, so a lost `model_live`
  line read as no live call and the replay could still be `faithful`. Each line now carries its writer
  and a sequence number, and each writer keeps a ledger beside the log, rewritten in place after each
  line with the numbers it tried to write, so a lost line, the last one too, is seen with the log never
  writable again. A lost line, numbered lines with no ledger, or a ledger that does not read (empty,
  torn) is the new divergence `event_log_incomplete` under every policy, so the verdict is not
  `faithful` and a strict replay fails; an event log from before the numbering is judged as before.
  Limit: the ledger follows the line, so a process killed between a failed line and its ledger update
  hides that line. See [replay modes](docs/architecture/replay-modes.md).
