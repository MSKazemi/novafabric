---
section: Security
---

- **Verification refuses a sealed manifest that repeats a key or holds a merge key.** Parsers keep
  the last value of a repeated key without a word, and a YAML `<<` merge adds values that the
  mapping's own keys override, so lines added to the sealed `capsule.yaml` were read by a person while
  `nova verify` compared the others and passed, also with `--strict`. It now exits 1 and names the
  line. NovaFabric writes neither, so a capsule as it was sealed is not affected.
