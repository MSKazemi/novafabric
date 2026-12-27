---
section: Security
---

- **A `crypto-shred` keeps a subject's key while a capsule that stays holds text that the key opens,
  also one captured under another `NOVA_PII_PEPPER`** (experimental). Before, such a capsule was not
  recognised, and the sweep could make its text unreadable. The item is `skipped`
  (`subject_in_retained_capsule`), or `inventory_incomplete` when a file of such a capsule cannot be
  read, also one with a line over 16 MiB. The key can go once those capsules are due for the shred too, or are deleted or purged;
  `nova pii erase` destroys it without looking at capsules. Only capsules directly in the swept
  capsule directory are looked at.
