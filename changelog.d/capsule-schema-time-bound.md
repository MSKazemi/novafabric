---
section: Fixed
---

- **Checking a stored capsule's tool schemas is now time-limited.** `nova replay`,
  `nova validate --schemas` and server replays evaluate them in a child process: at most 5 seconds
  per payload and 60 seconds per capsule. A check that does not finish has no verdict. A replay
  result then says `schema_drift_check: not_checked` and `exact` mode reports the capsule as not
  eligible; `nova validate --schemas` lists it and `--fail-on-schema-violation` exits `1`.
