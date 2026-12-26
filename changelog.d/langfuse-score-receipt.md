---
section: Added
---

- **Experimental: a detached receipt for imported Langfuse scores.** `build_langfuse_receipt` states,
  for each score of an exported file, how the capsule's score log holds it, with digests of the
  record, the capsule and the file; `check_langfuse_receipt` checks it again without Langfuse.
  Unsigned, Python API only; it names no dataset or experiment version
  ([guide](docs/integrations/langfuse.md)).
