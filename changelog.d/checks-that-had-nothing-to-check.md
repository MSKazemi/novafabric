---
section: Fixed
---

- `nova policy test` refuses an empty `--bundle` value, which ran the built-in tests instead of yours, and a
  bundle with no `.rego` file or no `test_` rule, where nothing is tested. Each exits 2, and the console's
  policy test answers such a bundle as not passed.
- `nova replay-equivalence check` notes on stderr that no call was compared when both trajectories are empty.
