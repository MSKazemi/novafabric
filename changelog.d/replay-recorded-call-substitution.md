---
section: Added
---

- **A replay verdict says whether any recorded call was substituted (experimental).** A capsule
  whose call inventory is empty now carries `nothing_recorded: true` in `replayability.json`, and
  `nova capture` says that nothing was recorded instead of "would serve every recorded call (0 model,
  0 tool)". A mocked replay's `fidelity` block carries the optional
  `recorded_call_substitution_exercised`: `true` when a recorded model or tool call was served,
  `false` when the launched process was observed and none was, and absent when that is unknown (for
  example a non-Python command). `nova replay` prints one extra line when it is `false`. Both fields
  are additive and optional, coverage facts rather than safety claims, and change no verdict, exit
  code or signed record. See [replay modes](docs/architecture/replay-modes.md#fidelity-verdict-adr-0321-experimental).
