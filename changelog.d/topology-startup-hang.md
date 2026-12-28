---
section: Fixed
---

- **`nova serve --topology` no longer hangs while it starts.** The layout worker was forked from a
  server that already had several threads, and could wait for ever for an import that one of them
  was doing; the server then never answered. Where Python's default is `fork`, the worker now uses
  `forkserver`.
