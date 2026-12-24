---
section: Security
---

- **Together project and organization keys (`tgp_v1_`, `tgo_v1_`) are now redacted** by the capture
  secret scanner (rule `together-prefixed-key`, pack 0.13.0) and in support bundles (ruleset v16).
  Before, only a bare 64-hex value was matched, so a current key stayed in clear unless a rule for its
  position, such as `Authorization: Bearer`, applied. Capsules already written are unchanged: if a
  captured workload printed such a key, check its capsules before you share them, and rotate the key.
