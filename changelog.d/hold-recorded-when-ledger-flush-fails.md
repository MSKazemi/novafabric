---
section: Fixed
---

- **A legal hold that reached the ledger is recorded in the audit log even when placing it then
  fails.** A failed flush of the hold ledger left the hold in effect with no audit entry. The call
  still fails; check `nova hold list` before you place the hold again.
