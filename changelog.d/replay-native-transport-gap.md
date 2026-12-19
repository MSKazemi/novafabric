---
section: Added
---

- **A replay now says when a process loaded `grpcio` or `uvloop` (experimental).** Both open their
  TCP connections in native code, which the replay's network observer does not see, so a model
  client built on either could reach a live service while the replay reported zero live calls and
  complete coverage. `replay_contract.network_observation_gaps` (additive, absent when empty) now
  names the transport, `network_observation_coverage` is `partial` (the connection count is a lower
  bound), and `nova replay` prints the gap next to the fidelity verdict. The transport is reported
  when it is loaded, not when a connection is proven. This is report-only: the fidelity verdict and
  `model_calls_live` are unchanged, and a verdict rule for the strict policy is planned.
