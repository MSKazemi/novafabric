---
section: Fixed
---

- **A missing `opa` binary is reported in one plain `warning:` line.** `nova export-evidence` and
  the other commands that check a policy printed Python's warning format, with a path inside the
  installed package and a line of source code. The message, the exit codes and the policy
  decisions are unchanged.
