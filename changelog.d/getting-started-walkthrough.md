---
section: Fixed
---

- **The getting-started path now runs as written on a new machine.** Step 4 of
  [Getting Started](docs/getting-started.md) clones the repository before using its example, Step 7
  no longer relies on bash array indexing (which zsh counts from 1), Step 9 creates the signing key
  before using it, and the auditor tutorial creates `~/.novafabric` before writing keys into it and
  exports from the restored capsule.
