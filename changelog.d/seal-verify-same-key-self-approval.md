---
section: Security
---

- **`nova seal verify` refuses an approval signed with the proposer's own key** (experimental). It
  now compares the keys and not only the certificate names, and fails check 4 (exit 6), as `nova
  promote approve` and protected labels already did.
