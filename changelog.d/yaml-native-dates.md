---
section: Fixed
---

- **An unquoted date in `capsule.yaml` now reads the same as a quoted one in the run list, search,
  reports, `nova query` and seal verification (works today).** YAML loaded it as a date object: the run
  list could fail when runs mixed the two forms, and `nova query` refused the capsule. Exporters that read
  `capsule.yaml` themselves, and other YAML files, are unchanged.
