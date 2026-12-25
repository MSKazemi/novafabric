---
section: Security
---
- **The dashboard audit log no longer stores a credential sent inside a value.** A connection string or token in a path, a name or an error text is replaced by `[REDACTED]` before a record is written, in its arguments, command line, error and extra fields. `nova audit-log export` now applies the same rules to the command line. Records written by an earlier version keep what they hold: the log is append-only.
