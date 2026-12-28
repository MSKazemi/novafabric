---
section: Fixed
---

- **The audit bundle and RO-Crate routes of `nova serve` follow the caller's scope.** Below `admin`,
  `capsule.yaml` in the archive is masked as on the other read routes, and files hidden by their name
  are left out (`.seal/` stays), and the bundle's `audit-report.json` shows `data_dir` as the report
  route does. The archive says what it lacks (`LEFT-OUT.txt` in the bundle,
  `novafabric:leftOut` in the crate). `admin` and the CLI get the same files as before. Experimental.
