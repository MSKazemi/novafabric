---
section: Fixed
---
- When a capture had lost records and then could not write `capture-health.json` (for
  example a full disk), the finished capsule read as one that had lost nothing.
  `capsule.yaml` now records it in `metadata.capture_health_not_written`, with the drop
  counts, and `nova diff`, the replayability summary, evidence completeness and the
  Inspect export report the losses as unknown or counted instead of absent.
