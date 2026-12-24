---
section: Fixed
---

- **An agent with a failing eval suite can no longer be promoted because another suite passed.**
  The promote gate read only the newest result, which is the last suite of a run. It now needs the
  latest result of every suite to pass, and the `promote` policy's `eval_score` is the lowest of
  them. This is a behaviour change: a promotion that passed before can now be refused.
- **`nova capture --require-asset-status` and `--require-registered` no longer pass when they cannot
  check anything.** Without `--asset`, or with an empty status list, the command ran the workload
  and exited `0`. It now exits `2` and runs nothing. Add `--asset <name@version>` to such a command.
- **`nova promote direct --significance-gate` now weighs the newest eval results first.** Read
  oldest first, a dozen old passes settled the test before any later failure was seen.
- **The reference `budget_gate.rego` denies a ceiling or `missing_evidence` mode it cannot read,
  and `dataset_license.rego` denies a dated dataset when `context.timestamp` is missing.** Both
  allowed them before. Fix the policy input if it now denies.
- **`nova assure-alarm` fires on late failures.** It read the window oldest first, so a dozen
  healthy runs gave `no-regression` whatever followed. It now reads the newest outcomes first;
  give the window oldest first.
