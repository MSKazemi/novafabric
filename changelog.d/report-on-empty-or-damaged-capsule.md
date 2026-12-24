---
section: Fixed
---

- **A report or export is no longer produced from an empty or damaged capsule.**
  `nova export-rocrate`, `export-aibom`, `export-nis2`, `export-nist-rmf`, `export-ropa`,
  `aibom generate`, `lineage export-prov`, `graph agent`, `evidence completeness`,
  `evidence bind-custody`, `pii status`, `memory lineage|trace`, `media list`,
  `energy report|verify`, `eval export-inspect` and `cost estimate` print one `error:` line,
  write nothing and exit non-zero when `capsule.yaml` cannot be read as a manifest. They do the
  same for a directory with no `capsule.yaml` and none of the records they read, except
  `pii status`, which reports that it found no manifest. The exit code is each command's
  existing failure code: 2 for `memory`, `media`, `energy` and `eval export-inspect`, 1 for the
  others. `evidence completeness --coverage` still reports on a damaged capsule.
  Upgrade step: this changes CLI behaviour, so a script that ran one of these on such a directory
  and relied on exit 0 now gets a non-zero exit.
