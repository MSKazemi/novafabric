---
section: Security
---

- **The `env.lock` of a server replay describes the command's environment.** It records only the variables the replayed command was given and names no project lock file; it no longer holds the server process's home directory, user, shell or other variables. `env.lock` of `nova replay` is unchanged.
