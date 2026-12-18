---
section: Fixed
---

- `nova diff` and `GET /api/diff`: aligning two long runs that made the same tool calls in the same order
  with different arguments no longer takes time proportional to the square of the number of calls (#270).
- Dashboard Diff tab: the structural diff no longer mounts a row for every pair of a long run; it lists the
  differing pairs 200 at a time and counts the unchanged ones it leaves out (#270).
- Dashboard Diff tab: the aligned comparison draws at most 300 rows per table, so a long run where nearly
  every call changed stays responsive; every differing pair is still reachable from the keyboard (#270).
