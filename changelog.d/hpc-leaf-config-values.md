---
section: Security
---

- **The Go HPC leaf checks the node ID and TLS directory it writes into its NATS config**
  (experimental). A node ID may now hold only letters, digits, `.`, `_` and `-`. No NovaFabric
  binary starts this leaf yet.
