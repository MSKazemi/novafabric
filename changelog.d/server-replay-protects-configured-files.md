---
section: Fixed
---

- **A server replay is refused when any file of the server's own lies where the replayed command can
  read.** The check now covers the configuration file, database, TLS certificate and key and offline
  key that the server's configuration names, and paths named by `NOVA_*` variables.
