---
section: Security
---

- **`nova restore --force` keeps the legal holds beside every linked capsule tree (experimental).**
  When it replaced the link to `<home>/capsules` or `<home>/runs`, the holds kept beside the link
  target were not copied, and nothing said so. They are now copied into `<home>/registries/` before
  the link is replaced, also when `NOVAFABRIC_CAPSULE_DIR` names another store, and `nova backup` names the hold ledgers beside each of them that a set leaves out.
  If you restored over such a link with an earlier version, check the holds beside the old link
  target and place them again.
