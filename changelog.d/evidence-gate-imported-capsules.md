---
section: Changed
---

- **`nova eval evidence-gate` no longer passes an imported capsule or a one-sided score config**
  (experimental). A capsule that was imported (unless you pass `--accept-imported-capsules`) or a
  score config pinned on one side only is `UNKNOWN`. The command exits 2 also when a side can be
  loaded but not compared ([CLI reference](docs/cli-reference.md#nova-eval-evidence-gate-experimental)).
