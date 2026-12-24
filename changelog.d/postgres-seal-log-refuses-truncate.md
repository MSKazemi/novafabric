---
section: Fixed
---

- **The Postgres seal log refuses `TRUNCATE` and changes to its tree heads.** Triggers covered only
  `UPDATE` and `DELETE` on the leaves. An existing log gets the new triggers the next time the
  owner of its tables opens it. An append no longer replaces a tree head that is already stored: it
  fails, because such a head shows that leaves were removed. The owner of the tables can still
  disable triggers, so a witnessed or anchored tree head remains the protection against the operator.
