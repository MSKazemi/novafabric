---
section: Added
---

- **The Ray Core guide says what an actor restart leaves behind** (experimental): the call that was
  running stays an incomplete capsule, and the restarted actor starts without the old context. Its
  grouping example now passes directories only, so a dead call's lock file is not reported. Live
  tests cover restarts, calls rerun after one, overlapping async calls and reused workers; they need
  Ray. See [the guide](docs/integrations/ray-core.md#actor-restarts-and-reused-workers).
