---
section: Fixed
---

- **`nova restore` no longer fails on the backup of a server that never sealed a capsule.** The
  promotion policy is kept in the seal log's file, so such a server has a `novaseal-merkle.db`
  without a log, and the restore ended with `Restore FAILED … not a NovaSeal Merkle log` although
  everything was restored. That file now counts as "no log"; any other file without the log's tables
  still fails. v0.122.0 has the same fault, which matters when you go back to it: see section 7 of
  the upgrade guide.
- **The server upgrade steps stop the server before the package is replaced.** The upgrade guide
  replaced the package under a running server, which then mixed modules of both releases (a replay
  failed with an `ImportError`), and it applied migrations while the old server ran, although
  v0.122.0 cannot store signatures once MetadataStore migration `v006` is applied.
- **The backup runbook says what a raw `pg_dump` of a server leaves out:** API keys, SCIM users,
  workspaces and webhooks are in the `registry.db` of the server's home, also with
  `--backend postgres`. `nova backup create --profile pg` includes them.
