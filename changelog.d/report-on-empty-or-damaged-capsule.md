---
section: Fixed
---

- **A report or export is no longer produced from an empty or damaged capsule.** `nova
  export-rocrate`, `export-aibom`, `export-nis2`, `export-nist-rmf`, `export-ropa`, `aibom
  generate`, `lineage export-prov`, `graph agent`, `evidence completeness`, `evidence bind-custody`,
  `cost estimate` and the `memory`, `media` and `energy` commands print one `error:` line, write
  nothing and exit 1 or 2 when `capsule.yaml` cannot be read, or when the directory holds none of
  the records they read. Upgrade step: a script that relied on exit 0 for such a directory now gets
  a non-zero exit.
