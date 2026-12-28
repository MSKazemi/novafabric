---
section: Fixed
---

- **A replay refused by the policy gate is a message, not a traceback.** `nova replay` with a
  write-permitting flag now prints the reason, the decision id and what would permit it, and exits
  `1`. The built-in `replay_mutating` policy still denies when `opa` evaluates
  it: it allows only the `admin` role, and `nova replay` sends no role. It now states that reason,
  which was empty.
