---
section: Fixed
---

- **No database is written inside a sealed capsule.** A database path taken from a variable
  (`NOVAFABRIC_DB_PATH`, `NOVAFABRIC_JOBS_DB`, `NOVAFABRIC_HOME` and the others), an option or a
  library argument that lands inside a sealed capsule is now refused before any file or directory
  is created. `MerkleLog` also refuses to write inside any capsule, sealed or not; opening one
  read-only still works. Where the refusal would stop an instrumented program (session index
  write-through, the object store's local WAL, the lineage consumer) it is one warning and no write;
  the WAL then lives in memory only and `nova lineage consume` exits with status 1.
