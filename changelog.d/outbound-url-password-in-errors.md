---
section: Security
---

- **A password in a configured URL is no longer written to logs or error texts (works today).** A failed
  RFC 3161 timestamp request, a failed federation shard query and a failed LLM-judge call quoted the full
  URL, `user:password@` included; the judge also put it in the result's `rationale`. If you configured such
  a URL, check kept logs and judge results, and rotate the password.
