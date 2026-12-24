---
section: Fixed
---

- **Lineage time travel handles every timestamp.** One that falls outside the years 1 to 9999 in
  UTC is refused (`nova lineage time-travel` exits 1, `GET /api/lineage/time-travel/{ref}` answers
  400) instead of a traceback or a 500. A year before 1000 no longer shows edges recorded later.
- `nova lineage provenance`, `blast-radius`, `replay-chain` and `time-travel` print a ref that holds
  square brackets as written. A ref such as `x[/y]` ended in a traceback.
