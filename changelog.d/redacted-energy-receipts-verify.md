---
section: Fixed
---
- **An energy receipt that a built-in secret rule redacted still verifies.** `payload_hash`
  is now computed again for a changed receipt whose hash matched before, as for
  `--masker`, so `nova energy verify` no longer reports the redaction as a mismatch. A
  receipt that did not verify before keeps its hash. Not covered: a receipts file over the
  size that is scanned in pieces.
