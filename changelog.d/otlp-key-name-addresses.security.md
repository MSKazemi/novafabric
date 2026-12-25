---
section: Security
---

- **OTLP trace ingest masks an e-mail address in an attribute name** (experimental). A sender that
  flattens a mapping keyed by address writes the address into the name, and names are recorded where
  values are withheld. The name is now written with `[REDACTED:email]` in the capsule and in the
  response. A token of no known form in a name still stays. Capsules already written are not changed.
