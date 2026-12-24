---
section: Fixed
---

- **The dashboard's command builder describes what each command does** (experimental). Several entries described
  another input or effect than the command has: `nova lineage import` was said to read a Parquet
  file from Spark or dbt, and it reads capsule directories; `nova report` was said to report on a
  run, and it lists the registry's assets. The builder also offered `nova promote direct --to
  deprecated`, which the command refuses, and preset port 7477 for `nova serve` and `nova server start`,
  whose defaults are 4321 and 7433. All 70 hand-written entries were compared with the command line, and a test now
  fails when one names an option, argument or choice that its command does not have.
