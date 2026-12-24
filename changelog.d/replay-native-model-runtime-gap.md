---
section: Fixed
---

- **A model call made by a native model runtime or a further native HTTP client is reported as
  a gap** (experimental). A replayed process that loads `baml_py`, `tensorzero`, `wreq`,
  `impit`, `httpr` or `tls_client` now reads `network_observation_coverage: partial` with the
  module in `network_observation_gaps`, and `--require-faithful` exits `4`. These open their
  connections outside Python, so replay did not count them while reporting complete coverage.
  The new names extend the `network_observation_gaps` enum in `replay-result.schema.json`.
  The fidelity verdict is then not `faithful`. The list is not every native client.
