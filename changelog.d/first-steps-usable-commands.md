---
section: Fixed
---

- **The first commands name a next step that works.** With a home directory that cannot be written,
  `nova init`, `nova seal init`, `nova capture` and the lineage warning say to set
  `NOVAFABRIC_HOME`; capture no longer blames an `-o` option you did not give. Paths in commands
  that `nova` prints are quoted, so they can be pasted when a path has a space. `nova serve` without
  `--experimental` no longer says that you gave it. Getting Started is shorter, quotes `$RUN`, and
  says how to uninstall.
