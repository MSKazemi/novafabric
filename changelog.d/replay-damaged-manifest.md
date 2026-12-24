---
section: Fixed
---

- **`nova replay` no longer prints a traceback on a damaged `capsule.yaml`.** Every mode now
  prints one line and exits `2`, as `nova diff` does. An empty `capsule.yaml`, or one that is
  not a mapping (or is
  an empty one, `{}`), is refused the same way instead of being replayed.
- **A refusal no longer says a seal was removed when that cannot be known.** When
  `capsule.yaml` cannot be parsed, there is no `.seal/` and the NovaSeal log holds seals,
  exports, `nova audit` and the dashboard now say it cannot be told whether the run was sealed.
  The capsule is still refused.
