---
section: Fixed
---

- **The console's result of a run is complete for the verify commands (experimental).** `nova consent verify` and
  `nova hitl context verify` now show Passed, Failed with a reason for each failed entry, or Nothing to check,
  instead of a plain list of fields. A record passes only when its status and every entry agree. Their run id can be
  picked from the runs the server lists. The command line of the form, with its Copy button, is the one that prints
  the result shown. A server that cannot run a command says so in one line. A table that scrolls up and down and has
  no clickable row can now be scrolled with the keyboard.
