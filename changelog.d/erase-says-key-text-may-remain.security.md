---
section: Security
---

- **An erasure says when the text of the destroyed key may still be in `dek.db`** (experimental). When another program begins
  to read the file while the key is destroyed, the old text stays in it until that program stops; only a log line said so.
  `nova pii erase`, `nova retention apply`, both REST erasures, `nova pii erasure-queue list` and the erasure panels of the
  dashboard now say it. The receipt has the optional field `key_text_may_remain`, and so has the `erasure.request` audit
  entry. Receipts of other erasures are unchanged. See [`nova pii erase`](docs/cli-reference.md#nova-pii-erase-subject_id).
