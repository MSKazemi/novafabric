---
section: Security
---

- **A mocked server replay no longer passes the server's environment to the command.** The command gets only program and library paths, locale and time zone variables, the job's directory as `HOME`, and the replay's own variables; nothing in a capsule or a request adds to them. A recorded program that needs a key or another variable of its own must be replayed with `nova replay`, which passes your environment as before.
