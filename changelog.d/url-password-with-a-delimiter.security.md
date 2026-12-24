---
section: Security
---

- **A database password containing `/`, `?` or `#` is now masked in captured text (works
  today).** A connection string such as `postgresql://user:pa/ss@host/db` reached the capsule
  in clear. Rule `url-password` (pack 0.12.1) reads these in PostgreSQL, MySQL and MariaDB
  URLs; the cases still missed are listed in the
  [Run Capsule reference](docs/architecture/run-capsule.md). Capsules already written are
  unchanged: check any that held such a connection string, and rotate the password.
- **A Merkle log location written without a scheme (`user:password@host`) is masked in
  messages that name it.** It is still opened as a file of that name, so use
  `postgresql://user:password@host/db` for a Postgres log, and remove a file or directory
  that such a value created.
