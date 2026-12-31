---
section: Security
---

- **CLI: more values read from a capsule or a file are printed as written.** Text such as `[conceal]` or
  `[bold]` in them no longer hides or restyles a line of a report, a value such as `[/x]` no longer ends a
  command with a traceback, and control characters in them are shown as escapes. Ordinary values print as
  before.
