---
section: Security
---

- **A capture through the warm daemon now uses your umask.** Files of the run were created with
  the daemon's umask, so under `umask 077` the capsule and files made by the workload could be
  readable by other users of the machine, unlike with `--no-daemon`. A run under other groups
  than the daemon's now goes direct. If you ran `nova daemon` with a more open umask than your
  captures, check the permissions of the capsules made through it.
