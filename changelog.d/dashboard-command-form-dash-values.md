---
section: Fixed
---

- **A value that starts with `-` can no longer become an option in a command the dashboard writes for you to copy.**
  An argument such as `--force` was written where `nova` reads it as an option, so a pasted value could
  change what the copied command does. The forms in the Commands tab, and the command lines on the other
  screens, now write the options first, then `--`, then the arguments, and quote every value. Commands without
  such an argument, and with plain values, keep their form.
- **The form of `nova kg ingest` no longer mixes up two fields.** The argument `capsule-dir` and the option
  `--capsule-dir` shared one value.
- **The form of `nova mcp serve` writes a scope that starts with `-` as `./-name`,** because the command refuses the
  bare name.
- **Two commands to copy on the compliance screens now run.** The audit panel showed `nova audit report` with a run,
  which that command does not take; it shows `nova audit map --capsule`. The examiner panel left out the format's own
  command and options.
