---
section: Fixed
---

- **A signed derived file is no longer refused at random.** `nova export-evidence --include-derived`
  refused some `system-card.intoto.json` files as holding a key, because a stretch of the random
  signature had the length of one. The rules for keys known only by length and alphabet no longer
  read `signatures[].sig` of a DSSE envelope when it has the form of an ed25519 signature. Keys with
  a known form are still refused there, and every other field and the decoded payload are scanned as
  before.
