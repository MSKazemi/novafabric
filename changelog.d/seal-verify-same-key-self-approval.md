---
section: Security
---

- **`nova seal verify` refuses an approval signed with the proposer's own key.** Only the two
  certificate names were compared, so one key with certificates under two names passed as two
  people. It now fails check 4 (exit 6), as `nova promote approve` and protected labels already did.
