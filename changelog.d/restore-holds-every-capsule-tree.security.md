---
section: Security
---

- **`nova restore --force` keeps the legal holds beside every linked capsule tree (experimental).**
  Holds kept beside the link target of `<home>/capsules` were copied into `<home>/registries/`
  before the link was replaced; those of `<home>/runs`, and of `<home>/capsules` when
  `NOVAFABRIC_CAPSULE_DIR` names another store, were not. All capsule trees are now handled the
  same way, and `nova backup` names the hold ledgers beside each of them that a set leaves out.
  If you restored over such a link with an earlier version, check the holds beside the old link
  target and place them again.
