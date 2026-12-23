---
section: Fixed
---

- **An agent with a failing eval suite can no longer be promoted because another suite passed.**
  The promote gate read only the newest result, which is the last suite of a run. It now needs the
  latest result of every suite to pass, and the `promote` policy's `eval_score` is the lowest of
  them.
- **`nova capture --require-asset-status` and `--require-registered` no longer pass when they cannot
  check anything.** Without `--asset`, or with an empty status list, the command ran the workload
  and exited `0`. It now exits `2` and runs nothing. Add `--asset <name@version>` to such a command.
