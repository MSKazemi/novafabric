---
section: Security
---

- **`nova verify` reads a removed seal as tampering when the seal log holds the run.** A capsule
  whose `.seal/` directory was deleted, with no unseal record explaining the removal, used to read as
  "not sealed", which cleared the finding. When the configured NovaSeal log holds a seal for the
  capsule's `run_id`, `nova verify` now exits 1 and reports the capsule as tampered. The match is on
  `run_id` alone; a deliberate removal recorded by `nova redact --force-unseal` still reads as
  unsealed.
  `POST /api/runs/{run_id}/verify` answers `tampered: true` for such a capsule. A copy of a sealed
  capsule made without its `.seal/` reads the same way. Only seals made from this release on record
  the `run_id`, so removing an older seal still reads as "not sealed".
