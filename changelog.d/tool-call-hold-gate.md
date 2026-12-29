---
section: Added
---

- **`record.tool` can hold a call until your own function approves it** (experimental). Off unless
  you pass `hold=`; fail-open on a timeout or error unless `hold_fail_closed=True`. Your
  function gets a deep copy of the arguments; arguments that cannot be copied count as an error. A captured
  record says whether the call was approved, denied, timed out or hit an error, and whether it ran.
  See `docs/python-api.md`.
