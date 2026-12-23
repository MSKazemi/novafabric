---
section: Fixed
---

- **`nova replay --help` and the CLI reference list every case that exits `2` (works today).** A
  project masking failure was missing from both. The documentation also says in more places that a
  run killed by a signal is recorded `aborted`, and the dashboard page says that a permissive replay
  also sends a model request it has no recorded answer for.
