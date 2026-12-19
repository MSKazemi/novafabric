---
section: Security
---

- **Redaction reads the `signature` of a `thinking` block with the prefixed-key rules only.**
  The signature is random base64, which the Cohere, Together and Mistral rules (keys known only by
  length and alphabet) matched by chance, so the block was rewritten and replay left it out. In
  `model-calls.jsonl`, for a `thinking` block in request messages or in a stored reply, those
  three rules no longer read that one field, so such a key without a prefix is not detected
  there. Keys with a known form are still redacted there, and every other field is scanned as
  before (experimental).
