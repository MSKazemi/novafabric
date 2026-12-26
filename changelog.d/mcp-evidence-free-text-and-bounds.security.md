---
section: Security
---

- **The MCP evidence server returns less free text from a capsule (experimental).** `verify_capsule`
  no longer quotes the recorded tamper note, or a `log-entry.json` id that is not a SHA-256, in
  `errors`. `get_capsule_summary`, `diff_capsules` and the run links of `get_capsule_lineage` return
  a manifest value only in its field's form (id, timestamp, number): a path, an e-mail address or a
  sentence is left out and the field named. A run link holding `@` is now withheld too.
