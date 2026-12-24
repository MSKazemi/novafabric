---
section: Fixed
---

- **`nova lineage consume` with a NATS URL that can never work fails at the first attempt (experimental).** A host name
  that does not exist, or is not a host name, was retried for two minutes. It is now one error line and exit 1. A server
  that refuses the connection is still retried as before, and so is a connection that is lost later.
