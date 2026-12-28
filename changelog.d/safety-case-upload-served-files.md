---
section: Security
---

- **The console's `safety-case verify` check *(experimental)* opens only the files of a run that the `read`
  scope is served.** A case that names another path gets it reported as refused, the same whether or not the
  file is there. `nova safety-case verify` is unchanged.
