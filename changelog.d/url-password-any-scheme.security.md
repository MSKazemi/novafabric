---
section: Security
---

- **A database or broker password containing `/`, `?` or `#` is now masked in captured text (works
  today).** Rule `url-password` reads such a password in every URL but `http(s)`, `ws(s)` and `ssh`
  ones, for example `postgresql://`, `redis://` or `amqp://`; before, it could reach the capsule in
  clear. The cases still missed are listed in the [Run Capsule
  reference](docs/architecture/run-capsule.md). Capsules already written are unchanged: check any
  that held such a connection string, and change the password.
