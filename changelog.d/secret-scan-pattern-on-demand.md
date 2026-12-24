---
section: Changed
---

- **The secret scanner compiles its largest pattern only for a text that can need it** (works today).
  The pattern that refuses an AWS key name followed by a gap longer than 4096 characters was compiled
  whenever NovaFabric was imported, in the CLI and in every captured process. What is redacted or
  refused does not change.
