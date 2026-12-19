---
section: Security
---

- **Where sealing is configured, `nova audit` scores only files that a verifying seal covers, so
  deleting a capsule's seal no longer raises the score.** The new `--require-seal` flag of
  `nova audit map`, `report`, `bundle` and `coverage` applies the same rule on any host. A file under
  a broken seal is no longer counted anywhere. Capsules with no seal are reported with a
  non-blocking `integrity_not_established` finding (additive report fields `seal_required`,
  `evidence_integrity_not_established` and `integrity_not_established_capsule_ids`).
  Behaviour change: with NovaSeal configured, capsules that were never sealed stop counting, so a
  gate that passed can now fail. Without NovaSeal, unsealed capsules are counted as before.
