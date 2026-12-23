---
section: Fixed
---

- **`nova diff` no longer passes runs that differ or were not fully captured.** It now reports a
  different run `status` or `exit_code`, a different `gen_ai.response.model`, finish reason or
  `error.message`, and a boolean that became a number (`false` to `0`). With `--assert-no-regressions`, a capsule whose capture did
  not finish exits `2` when nothing else differs. A pipeline that passed on such a pair now fails.
