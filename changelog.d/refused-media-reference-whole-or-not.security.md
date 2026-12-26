---
section: Security
---

- **`nova provenance bind` no longer records part of a long refused media reference.** A `blob_ref` over 200
  characters that is refused is recorded by its length, not its first 200 characters: the start of an
  e-mail address or key at the cut could pass the rules that clean a facet for a role below `admin`.
