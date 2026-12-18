---
section: Fixed
---

- **A synthesised Inspect `.eval` export no longer loses samples or reports a failed run as
  successful.** When the original bytes cannot be returned, `export_eval_archive` now writes every
  imported sample, including errored and unscored ones, keeps the source run status and sample
  totals, and accepts sample ids that contain `/` (such as `HumanEval/0`). Experimental;
  see `docs/inspect-eval-logs.md`. Tests: `tests/eval/test_inspect_eval_log.py`.
