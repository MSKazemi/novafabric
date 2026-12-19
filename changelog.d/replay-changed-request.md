---
section: Changed
---

- **Behaviour changes: a mocked replay now fails when the model request changed.** Replay
  serves responses by position, so another prompt or model used to get every recorded
  response and be reported as successful. Such a request is now the divergence
  `model_request_mismatch`: the recorded response is still served, and the replay ends
  `status: failure` (exit `1`; `4` under `--require-faithful`; verdict `diverged`). The
  message names the first differing call and where the difference is, without prompt text.
  This applies to existing capsules. A request that cannot be compared gives the verdict
  `not_compared`. Upgrade step: if you change a prompt or model on purpose, pass
  `nova replay --allow-request-changes`. The tool-result echo check itself stays
  report-only, but a request that carries another tool result is a changed request and now
  fails. A prompt that holds a UUID or a temporary path made by the workload, and parallel
  model calls that start in another order, are reported as changed. A request that differs
  only in text written like a date or a time of day is noted as
  `request changed: time values only` and does not fail (a heuristic: an edited date is
  noted the same way). See
  [changed model requests](docs/architecture/replay-modes.md#changed-model-requests-experimental).
