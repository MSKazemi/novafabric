---
section: Security
---

- **Verification refuses a sealed manifest that repeats a key.** Parsers keep the last value of a
  repeated key without a word, so lines added above the sealed ones of `capsule.yaml` were read by a
  person while `nova verify` compared the lines below them and passed, also with `--strict`. It now
  exits 1 and names the line. NovaFabric writes no repeated key, so a capsule as it was sealed is not
  affected.
