---
section: Fixed
---

- **An AI-BOM that records a model or dataset digest can be exported.** `nova export-evidence
  --include-derived` refused such an `aibom.json` as holding a key, because a SHA-256 digest has the
  shape of one. The rules for keys known only by length and alphabet no longer read
  `components[].hashes[].content` of a CycloneDX document when the entry is a SHA-256 hash object.
  Keys with a known form are still refused there, and the same value in any other field still is.
