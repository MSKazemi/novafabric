---
section: Fixed
---

- **The Operations and Infra tabs no longer look healthy when the status is not known.** While the
  server is unreachable, the Operations tab and the Infra tab's Collector, Backups and Object Capsule
  Store cards mark what they show as stale, and they read again when it is back. A failed check no
  longer leaves *Detected*, *live* or *signed* showing as current, a failed daemon lookup reads
  *Status unknown* instead of *Not running*, a manifest chain that could not be read is no longer
  reported as having no entries, and a refused read removes what those Infra cards showed.
