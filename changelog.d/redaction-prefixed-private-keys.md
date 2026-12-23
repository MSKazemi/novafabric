---
section: Security
---

- **A private key printed with a prefix on every line is redacted.** A PEM private-key body is
  now also found when each line carries a line number, a file name (`grep -H`), a diff `-` or
  `+`, `>` quoting, a `#`, `//`, `*`, `;` or `|` mark, or a numeric timestamp. This is best
  effort: other line prefixes, such as a log level, are still not detected.
