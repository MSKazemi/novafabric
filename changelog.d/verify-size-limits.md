---
section: Fixed
---

- **Evidence Bundle verification bounds what it parses.** An envelope, a redaction proof or a signed
  manifest over 64 MiB or 2,000,000 JSON values is refused, as are envelopes totalling over 256 MiB or
  4,000,000 values, proofs and signed manifests totalling over 256 MiB or 8,000,000 values, and a
  `manifest.json` over 4,000,000 values.
- **`migrate_from_ocs` bounds the lineage it reads.** A capsule whose `lineage.jsonl` is over 64 MiB,
  250,000 lines or 4,000,000 JSON values is reported as unreadable. A committing call whose runs hold over
  500,000 edges, 256 MiB or 8,000,000 values raises `MigrationTooLargeError` before writing anything: pass
  fewer `run_ids` at a time.
- **The offline browser verifier refuses more of what `nova verify` refuses**, including ZIP features
  Python does not read, deeply nested JSON, integers over 4,300 digits and non-canonical base64 in a key.
