---
section: Fixed
---

- **A session bundle whose member was edited under its seal is no longer accepted.** `nova session verify-bundle`
  and `nova session import` checked members only against the bundle's own unsigned index; they now also verify each
  member's seal. Unsealed members are still accepted.
- **Exports no longer leave out a directory they cannot read.** A capsule subdirectory without read permission was
  skipped and the export reported success. `nova export-blob`, `nova session export` and the other exports that
  list a capsule now fail instead, and so does `nova backup create`.
- **Importing the same `nova export-blob` batch twice no longer reports a collision** for a capsule whose export
  left out files added after sealing, or carried a seal note.
