---
section: Fixed
---

- **More commands refuse a missing or unusable input instead of answering with an empty result**
  (works today). `export-model-independence` (`--data-dir`, `--policy-db`), `suggest-register
  --runs-dir`, `drift collect --lineage-db`, `insights --cost-db`, `policy list --bundle`,
  `experiment list --experiments-dir`, `view list --views-dir`, `server api-key list`,
  `server list-scim-events` and `server usage export|reconcile` (`--db-path`) exit `2` when the
  named path does not exist, and no longer create a database there. `serve --experimental` exits
  `2` when the registry is not a SQLite database. `eval evidence-gate` still prints its report
  but exits `2` when a side cannot be loaded or evaluated. `kg audit` exits `1` when the store
  cannot be read. An existing empty database or directory is still a success. A script that
  relied on a named path being created, or treated as empty, must create it first.
