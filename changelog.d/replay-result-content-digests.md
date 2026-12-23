---
section: Security
---

- **A replay result now holds keyed digests instead of compared content.** In
  `replay_result.yaml`, the CLI and the dashboard, the values of intervention checks
  (also in the intervention `capsule.yaml`), the messages of tool-call schema errors and
  the file names of the `file_effects` and `file_writes_not_recorded` fidelity checks
  are withheld; `passed`, `equal` and the verdict are decided as before. Run the replay
  with `NOVA_CAPTURE_LEVEL=forensic` (or `air_gapped`) to keep the values. Without a
  usable content-digest key neither a value nor a digest is written
  ([replay modes](docs/architecture/replay-modes.md#what-the-result-keeps-of-content)).
