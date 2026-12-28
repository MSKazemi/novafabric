---
section: Fixed
---
- **A capture hook that silently did not install marks the capsule.** A plugin hook whose
  constructor or `install()` raises, and a library hook whose own import of an installed
  library fails, or finds nothing to patch, now count as a loss: `wire_capture` reads
  `scoped-truncated` and `capture-health.json` counts it. Before, only a warning, or
  nothing, said that those calls were not recorded.
