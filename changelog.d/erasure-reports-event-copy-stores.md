---
section: Changed
---

- An erasure report now also names these stores when they are configured or present, because
  they keep a copy that is not cleared (experimental): NATS JetStream, `OPENLINEAGE_FILE` /
  `OPENLINEAGE_URL`, local spool segments, and the DuckDB and ClickHouse evidence stores. No
  network connection is made to decide. On a host with one of them, `nova capsule delete` and
  `nova retention apply` now exit 4.
- `nova pii erase`, `nova pii status`, `nova pii erasure-queue list` and
  `GET /api/compliance/erasure/status` add an optional `not_erased` field once data has been
  erased. Their exit codes and status codes are unchanged.
- The server and dashboard delete routes add an optional `residue` field when bytes of a deleted
  capsule stay on disk.
