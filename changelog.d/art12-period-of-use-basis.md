---
section: Fixed
---

- **The Art. 12 report no longer states an AI Act basis for `period_of_use` unless a remote
  biometric identification system is declared.** The provision that row cites is a duty for those
  systems only. For other reports, `requirements[].basis` is now the new value `not_stated`; with
  `remote_biometric_identification=True` it stays `ai_act`. The row and its status are unchanged,
  and reports written earlier still load. A consumer that validates `basis` against the previous
  three values needs to accept the fourth.
