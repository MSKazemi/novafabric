---
section: Fixed
---

- **Commands with an output option no longer write over a sealed file.** `nova export-aibom`,
  `nova export-hipaa-proof`, `nova export-system-card`, `nova lineage export-prov` and the other
  commands with an output option (`--output`, `-o`, `--out`, `--report` and the like) wrote over a
  file a capsule's seal covers when the option named one, after which `nova verify` failed. They
  now exit 2 and write nothing. An output option that names a path outside the capsule, or a new
  file inside it, works as before.
