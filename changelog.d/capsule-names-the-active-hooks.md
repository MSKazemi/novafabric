---
section: Added
---

- **A capsule says which capture hooks were active (experimental).** `nova capture` writes
  `metadata.wire_capture_hooks`, the hooks that the workload's Python processes had in place. When
  there was none (a program that is not Python, `python -I`, a container without NovaFabric) it writes
  `metadata.wire_capture: not-reported` or `none-active` with the reason, so a call count of `0` no
  longer looks like "no calls were made"; when calls were recorded all the same, for example by
  `nova api-proxy`, the reason says that others may be missing. This helps most when a Kubernetes Job runs `nova capture`
  itself. `nova evidence completeness` fills `active_hooks` from it, and `--coverage` names the gap
  under `not_captured`, also for `--runner kubernetes`. The
  [operator guide](docs/operator-guide.md#nova-capture-inside-the-pod-experimental) no longer says
  that the Kubernetes runner loads the hooks.
