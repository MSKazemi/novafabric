---
section: Security
---

- **A NATS URL list no longer shows a password in the log when its first entry has no scheme.** For a
  value such as `user:password@a:4222,nats://user:password@b:4222`, the log and console lines that name
  the broker hid only the last entry's credentials. They now show only the part after the last `@`,
  after a scheme NATS accepts (`nats`, `tls`, `ws`, `wss`). A single URL with a scheme was already
  redacted.
