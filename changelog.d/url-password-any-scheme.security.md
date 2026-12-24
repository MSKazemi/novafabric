---
section: Security
---

- **A Redis, MongoDB, AMQP or NATS password containing `/`, `?` or `#` is now masked in captured
  text (works today).** Rule `url-password` (pack 0.13.1) reads such a password in every URL but
  `http(s)`, `ws(s)` and `ssh` ones; before, only in PostgreSQL, MySQL and MariaDB URLs, so
  `redis://user:pa/ss@host/0` reached the capsule in clear. The cases still missed are listed in
  the [Run Capsule reference](docs/architecture/run-capsule.md). Capsules already written are
  unchanged: check any that held such a connection string, and change the password.
