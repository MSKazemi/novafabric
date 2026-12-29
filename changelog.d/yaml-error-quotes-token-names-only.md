---
section: Security
---
- **An error about unreadable YAML keeps only the names PyYAML gives its own tokens.** It kept
  any quoted lowercase words between angle brackets, which a document can write itself in a
  verbatim tag, so words from a `capsule.yaml` could appear in the errors that `nova verify`
  and the MCP evidence server's `verify_capsule` (experimental) report.
