---
section: Fixed
---

- **A cycle comparison lists every earlier failure that is not resolved as a gap** (experimental).
  A case that goes from `fail` to `error` or back, one that is `not_run` in the later cycle, and one
  that is missing because the later cycle declares no evaluation results at all were left out of
  the gaps. They are `still_failing`, `failing_case_not_rerun` and `failing_case_dropped`, for which
  `nova diff --cycles --assert-no-regressions` exits `1`. See
  [Comparing two assessment cycles](docs/assessment-cycle-diff.md).
