---
section: Fixed
---
- The synthetic scale workload no longer reports `PASS` when a budget stopped the API read-back or
  a sweep size; it reports `INCOMPLETE` and lists what was not finished. It also fails on capsule
  stores or lineage rows that the plan did not ask for, and an unreadable manifest fails the run
  instead of stopping the check with a traceback.
