---
section: Changed
---

- **An approval note may be at most 4,000 characters.** `nova approve` refuses a longer one with exit code 1,
  the dashboard's approve route with **400**, and `approve_asset` with `ApprovalNoteTooLongError`. No approval
  is recorded then.
