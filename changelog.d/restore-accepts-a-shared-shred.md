---
section: Fixed
---

- **`nova restore` no longer fails after a crypto-shred of a subject with several capsules** (experimental).
  The sweep logs the first capsule with its erasure receipt and the others as `already_shredded` with the same
  receipt. The restore called the others unresolvable and failed each time it read that log. Logs that already hold
  such records now restore; the receipt of the first capsule is still needed.
