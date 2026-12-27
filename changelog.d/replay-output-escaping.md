---
section: Security
---

- **`nova replay` no longer passes control characters from a capsule to the terminal.** Tool
  names, transports, model-call hosts, paths and messages built from them are shown with each
  control, newline and bidi character spelled as its escape, in the `--dry-run` report (and
  `dry_run_report.txt`) and in the summary of a run. `replay_result.yaml` keeps the raw values.
