---
section: Fixed
---

- **Eval commands no longer pass when nothing was evaluated.** These are behaviour changes:
  - `nova eval offline` exits `2` and records no score when the contract check finds no records,
    the metamorphic check finds no pair to compare, or `--declared-tools` names no tool. It scored
    `1.0` or `True`.
  - `nova experiment run` exits `2` when no item was scored (for example no `expected` values),
    and without `--baseline` when any item errored. It exited `0`.
  - `nova experiment compare` and `run --baseline` exit `3` (regression) when an item scored in
    the baseline has no score in the candidate. A candidate that crashed on those items passed.
    The comparison record has `exit_code: 3`, lists them in `unscored_item_ids`, and its policy
    input says `regression_detected: true`, so the promotion gate refuses it. A record with that
    field does not validate against an earlier release's schema, which allows no extra fields.
  - A judge consensus is no longer `pass` unless the passing judges outnumber the failing and the
    errored ones together.
  - `POST /api/eval/run` returns `passed: false` when the suite's metrics contradict its verdict,
    as `nova eval run` already did.
