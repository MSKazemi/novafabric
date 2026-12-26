---
section: Fixed
---

- **The coverage report says when a capture may have a gap** (experimental).
  `nova evidence completeness --coverage` listed nothing under `not_captured` for a capsule whose
  `metadata.wire_capture` is `scoped-truncated`, although model and tool calls may be missing from it.
