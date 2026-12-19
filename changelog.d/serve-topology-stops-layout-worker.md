---
section: Fixed
---

- **Stopping `nova serve --topology` (or `--tv5`) with SIGTERM no longer leaves processes running.** The
  server now waits for its 3D layout process to exit before it stops, and ends a layout that is still
  running after a few seconds.
