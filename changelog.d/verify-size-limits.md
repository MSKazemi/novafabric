---
section: Fixed
---

- **Evidence Bundle verification bounds what it parses.** An envelope, a redaction proof or a signed
  manifest over 64 MiB or 2,000,000 JSON values, envelopes totalling over 256 MiB or 4,000,000 values, and
  a `manifest.json` over 4,000,000 values are refused. `nova lineage migrate` reports a capsule whose
  `lineage.jsonl` is over 64 MiB or 250,000 lines as unreadable.
- **The offline browser verifier refuses more of what `nova verify` refuses**, including ZIP features
  Python does not read, integers over 4,300 digits and non-canonical base64 in a key.
