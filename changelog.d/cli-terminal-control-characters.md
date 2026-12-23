---
section: Security
---

- **Recorded text can no longer send sequences to the terminal through most CLI output.** ESC,
  other control characters and bidi embedding, override and isolate characters
  in capsule values, error messages and paths are now shown as escapes
  (for example `\x1b`) where the CLI prints them with Rich markup escaping, and in the text output
  of `nova diff`, `nova search`, `nova query`, `nova view`, `nova events`, `nova comment`,
  `nova lineage`, the replay fidelity lines and the forensic timeline. Newlines and tabs are
  unchanged. JSON output, raw content written to stdout and views not listed here are not covered.
