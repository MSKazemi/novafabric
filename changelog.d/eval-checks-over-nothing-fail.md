---
section: Fixed
---

- **Eval commands no longer pass when nothing was evaluated** (experimental). These are behaviour
  changes:
  - `nova eval offline` exits `2` and records no score when its check finds nothing to compare.
  - `nova experiment run` exits `2` when no item was scored, and without `--baseline` when any item
    errored. It exited `0`.
  - `nova experiment compare` and `run --baseline` exit `3` (regression) when an item scored in the
    baseline has no score in the candidate, and the promotion gate refuses that comparison.
  - A judge consensus is `pass` only when the passing judges outnumber the failing and errored ones.
  - `POST /api/eval/run` returns `passed: false` when the suite's metrics contradict its verdict.
