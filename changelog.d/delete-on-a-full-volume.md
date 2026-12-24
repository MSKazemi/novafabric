---
section: Fixed
---

- **A delete no longer loses its audit entry when the audit log's volume is full.** `nova capsule delete` and
  `nova retention apply` erased the capsule, then failed to write the entry and ended in a traceback. Every
  delete, the server and dashboard routes included, now claims room for the entry first and is refused while the
  capsule is whole. If the entry is lost all the same, the commands print it for you to keep.
- **The delete commands say what to do on a full volume.** They ended in a traceback ("disk I/O error"). They now
  exit 1 with the cause and the next step, and `nova capsule delete` needs less free space. A volume with no space left at all
  still has to be given a few megabytes first: see
  [Deleting on a full volume](docs/ops/incident-runbook.md#deleting-on-a-full-volume).
- **`DELETE /api/runs/{run_id}` of `nova serve` answers 507 `storage_full` in more cases**, such as a registry that cannot be
  opened, instead of a bare 500. When the capsule is gone and only its audit entry was not written, it says
  `audit_append_failed`, as `nova server` does.
- **`expire-metadata` on a full volume no longer leaves an empty marker**, which the next sweep read as "already
  expired".
