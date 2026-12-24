---
section: Fixed
---

- **`nova backup create` names signed bundles it left out without a word (works today).** The coverage
  table now names `promote/` (signed proposals and approvals), also in
  `~/.local/share/novafabric/promote/`, and every store a variable moved out of the home, such as
  `NOVAFABRIC_EVIDENCE_DIR`, `NOVAFABRIC_SESSION_DIR` and `NOVAFABRIC_DB_PATH`. What goes into a set is
  unchanged: back up the named stores yourself.
- **`nova restore` of a v0.122.0 or earlier backup** also warns that Evidence Bundles (`evidence/`),
  `replays/` and `promote/` are not in it.
