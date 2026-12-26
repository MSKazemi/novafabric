---
section: Security
---

- **A verification error repeats a value of an unsigned seal file only when it is well formed (works
  today).** `nova verify`, the server's verify route and the MCP evidence server quoted whatever
  `log-entry.json` held in `root_hash`, `root_version` or `entry.capsule_id`, and whatever the seal
  envelope held in `payloadType` or the signing-intent label, and the manifest name the payload
  claims. Anything else than the field's form now reads `(not well formed)`.
