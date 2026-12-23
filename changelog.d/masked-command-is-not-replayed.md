---
section: Fixed
---

- **A recorded command with a masked argument is no longer re-run.** `nova replay` reported such a
  capsule as re-executable and ran it with the redaction marker as the value, which showed up as
  `diverged` without the cause. It is now refused before anything is spawned
  (`error.guard: argv_redacted`). A flag that starts `--show-`, `--print-`, `--ask-` or `--prompt-`
  is taken as a switch, so the argument after it is no longer masked.
