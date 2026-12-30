---
section: Fixed
---

- **Console: Storage marks what it read before an outage as stale** (experimental). While the
  server is unreachable, the view says its figures were read before, drops the result of an
  earlier "Validate WORM setup", and reads again when the server is back.
