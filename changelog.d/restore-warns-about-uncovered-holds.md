---
section: Fixed
---

- **`nova restore` warns when the backup never covered legal holds.** A backup of v0.122.0 or earlier
  leaves out `registries/` (legal holds, WORM locks, retention policies) and `sessions/` without a
  word, and the restore ended with "verification chain passed", so a capsule on hold could be deleted
  afterwards. The set's own manifest decides, and the exit code does not change.
  `RestoreResult.notices` carries the same text. It also warns when the backup itself recorded that it
  left out legal holds in a legacy location, or could not look for them; only `nova backup` said so before.
- **The refusal of a killed run names the command that recovers it.** It adds `--legacy` when
  `nova doctor --recover` would skip the run without it, as for one started by v0.122.0 or one whose
  workload outlives the killed `nova capture`, and no longer says "try again": the capsule stays
  incomplete, and evidence export still refuses it.
