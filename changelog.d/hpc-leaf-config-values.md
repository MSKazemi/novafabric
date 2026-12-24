---
section: Security
---

- **The Go HPC leaf refuses a node ID or TLS directory that would change its NATS config.** Both were
  written between quotes without a check, so a quote and a line break in one could add settings, such as
  a listener on every interface. A node ID may now hold only letters, digits, `.`, `_` and `-`. No
  NovaFabric binary starts this leaf yet.
