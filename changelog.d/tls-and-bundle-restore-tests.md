---
section: Added
---

- **CI now tests `nova server start` over TLS and always tests the Compose bundle's database
  restore.** One test starts the server with a certificate from a throwaway CA: only a client that
  trusts that CA gets an answer. The bundle's upgrade check restores the pre-upgrade `pg_dump`
  backup on every run; before, it did so only when the older release failed to start
  ([native listener TLS](docs/ops/server-deployment.md#native-listener-tls-adr-0241-experimental)).
