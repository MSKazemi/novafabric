---
section: Fixed
---

- `nova policy test` refuses an empty `--bundle` value, which ran the built-in tests instead of yours, and a
  bundle folder with no `.rego` file, where nothing is tested. Both exit 2.
- `nova replay-equivalence check` notes on stderr that no call was compared when both trajectories are empty.
