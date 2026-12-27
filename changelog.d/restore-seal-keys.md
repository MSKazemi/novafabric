---
section: Fixed
---

- **`nova restore --restore-keys` puts seal keys where `novaseal.yaml` names them.** They were
  written to the home root, so captures stopped being sealed and the restore said nothing. Keys
  named inside the target home now go to their own paths, and the restore fails with a
  `seal-config` step when the restored configuration cannot use them, for example after a restore
  into a home at another path.
- **The restored audit log is readable by its owner only.** It was written with mode 0644.
- **A backup names the earlier seal logs it leaves out.** Logs listed in `previous_merkle_dbs`
  were left out without a word; `nova backup create` now reports them in the coverage row
  `seal-previous-logs` and `nova restore` repeats it.
