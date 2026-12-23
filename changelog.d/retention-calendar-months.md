---
section: Fixed
---

- **Retention windows count calendar months and years.** `P6M` or `P4Y` no longer falls due a
  few days early. Upgrade note: a month window that spans February now falls due up to two
  days sooner than the old 30-days-a-month rule. Run `nova retention plan` to review.
