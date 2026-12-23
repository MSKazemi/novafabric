---
section: Fixed
---

- **Two registry writers at the same time can no longer undo each other on a protected label.** A move
  or protection change that one checker rejected could still be applied by another's approval, two
  pending moves could exist for one label, and a concurrent `protect` could lower the required
  approvals without maker-checker.
- **`nova unregister` no longer deletes, without `--force`, a version that was promoted while it ran.**
- **`nova promote approve` now prints an error, not a traceback,** when the asset's status moved on
  since the proposal (exit 1).
