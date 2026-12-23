---
section: Fixed
---

- **An unquoted date in `capsule.yaml` now reads the same as a quoted one (works today).** YAML loaded it
  as a date object: the run list could fail when runs mixed the two forms, and `nova query` refused the
  capsule. Every YAML file NovaFabric reads now keeps a valid date or timestamp as the text written.
