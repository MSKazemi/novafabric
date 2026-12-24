---
section: Security
---

- **More commands refuse a URL given where a local path is expected** (works today). Options that
  name a capsule store, a NovaFabric home, another local store or a database file, such as
  `nova capsule delete --capsule-dir`, `nova backup create --home`, `nova kg audit --path` and
  `nova server api-key create --db-path`, printed a database URL with its password or created
  directories named after it. They now exit `2`, print no part of the value and create nothing.
  `nova seal log verify --db` and `nova ledger verify --merkle-db` still take a Postgres DSN.
  `--capsule-dir`, `--data-dir` and `--spool-dir` options that reported a missing directory with a
  usage error now report it as `is not a directory`, still with exit `2`. If you gave one of these
  options a database URL, delete the directory it may have left (its name starts with the URL
  scheme and `:`) and change that password if others could read the output or the directory.
