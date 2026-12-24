---
section: Security
---

- **More credentials right after an escape are masked in capsules** (works today; rule pack 0.15.1). The keys of
  AWS, GitHub, Slack, Google, GitLab and Stripe, JSON Web Tokens and `Bearer` tokens are now also recognised right
  after every escape of a Python, C, JSON or shell string (`\0`, `\012`, `\v`, `\U0001f511`) and after a colour code
  written as one (`\033[0m`). In `Bearer x2_password="…"` the value is masked and not its name.
  Capsules already written are unchanged. **What may change for you:** a mocked replay of a capsule made with an
  older rule pack reads `not_compared` when its output was masked and differs. Capture the run again.
- **Support bundles, `nova serve` error logs and SIEM exports mask all AWS key IDs that a capsule masks** (works
  today; redaction ruleset `v21`). Key IDs that start with `ABIA`, `ACCA` or `A3T` were kept.
