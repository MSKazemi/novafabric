---
section: Changed
---

- **A replay now says when a process loaded `grpcio` or `uvloop` (experimental).** Both open their
  TCP connections in native code, which the replay's network observer does not see, so a model
  client built on either could reach a live service while the replay reported zero live calls and
  complete coverage. `replay_contract.network_observation_gaps` (additive, absent when empty) now
  names the transport, `network_observation_coverage` is `partial` (the connection count is a lower
  bound), and `nova replay` prints the gap next to the fidelity verdict. The transport is reported
  when it is loaded, not when a connection is proven. The fidelity verdict and
  `model_calls_live` are unchanged by it, so such a run can read `faithful`; `nova replay
  --require-faithful` now exits `4` whenever `network_observation_coverage` is `partial`, whatever
  made it partial (a loaded `grpc` or `uvloop`, or a child process that could not report in), and
  prints the reason. The gate is opt-in; default verdicts, exit codes and output are unchanged.
