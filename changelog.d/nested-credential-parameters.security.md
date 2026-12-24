---
section: Security
---

- **A credential under a nested parameter name is now masked in capsules** (works today). The value
  of a parameter such as `user[password]` or `auth[token]` was kept in clear in recorded request
  URLs and in other captured text. Rule `url-credential` (pack 0.12.2) and the recorded-URL mask now
  go by the innermost name. Capsules already written are unchanged: if a captured workload sent a
  credential this way, check `model-calls.jsonl`, `network_events.jsonl` and `outputs/` of its
  capsules before you share them, and rotate the credential. A nested `key` or `code` is kept, as in
  `filter[key]`; the [FAQ](docs/faq.md#what-does-the-secret-scan-not-catch) lists what is not masked.
