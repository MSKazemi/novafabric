---
section: Fixed
---

- **A command given a killed run says that the run never finished (works today).** `nova replay`,
  `nova diff` and the other commands that take a run id or a capsule path said "No capsule at path"
  or "No capsule found" for a folder that was there. They now say that the folder exists, that its
  capture was killed or failed, and which `nova doctor --recover` command masks the secrets in it;
  a run that is still being captured is named as such. `nova validate <run id>` and
  `nova verify <run id>` report on the unfinished run as they do for its path. Exit codes are
  unchanged.
