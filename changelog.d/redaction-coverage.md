---
section: Security
---

- **Redaction covers more of what a capsule records.** The secret scanner (rule pack
  0.9.0, 27 rules) now also masks PEM private-key bodies, JWTs, bearer tokens, Slack,
  Google API, GitLab and Stripe live keys and `access_token` URL values. A recorded
  command has the value after `--password`, `--token` or `--api-key` style flags
  masked. `nova api-proxy` and `nova mcp-proxy` used outside `nova capture` now redact
  each record before writing it, and `nova api-proxy` no longer prints or records
  credentials given in `--upstream-url`. `env.lock` records the allowed environment
  variables by exact name (the `LC_*` family aside) and drops secret-looking names.
  The support-bundle redaction ruleset is now `v7`.
