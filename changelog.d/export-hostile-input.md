---
section: Fixed
---
- **Exports hold up against odd capsule and incident input.** A far-future incident date no
  longer breaks the incident list; one unreadable `capsule.yaml` no longer stops the ISO
  42001 package; PROV, AIBOM and CAT exports name or skip bad values instead of failing.
- **Reports say what they did not read.** Annex IV, NIS2, AIBOM and the adverse-action pack
  no longer present a file they could not use as one that is not there. `nova export-nis2` now refuses a capsule whose tool-permission log is a link or a special file.
- **The public incident export checks long text in linear time.**
