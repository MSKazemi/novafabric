---
section: Security
---

- **Database passwords are masked in more malformed addresses**, such as one whose user name holds
  `@`. This covers Merkle log locations, the `host/dbname` form (now `unknown/unknown` when the
  address cannot be split safely) and `nova support-bundle` (redaction ruleset `v13`).
