---
section: Security
---

- `nova import` now limits what it reads: 64 MiB for `export-manifest.json` and 2 GiB for each
  member blob. An over-limit input refuses the whole import (exit 3) and stores nothing.
