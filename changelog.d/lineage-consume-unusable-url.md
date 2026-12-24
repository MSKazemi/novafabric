---
section: Fixed
---

- **A NATS URL that can never work fails at the first attempt (experimental).** `nova lineage consume` and
  `nova kg ingest --source nats` retried a host name that does not exist, or is not a host name, for two minutes. It is
  now one error line and exit 1, and `nova collector rebuild` names the reason instead of `NoServersError`. A server
  that refuses the connection is still retried as before, and so are a connection that is lost later and a host name
  that only the cluster advertised. A TLS certificate that cannot be verified also ends the first attempt, with a
  message of its own.
