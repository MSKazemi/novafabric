---
section: Fixed
---

- **Console: Incidents marks what it read before an outage as stale** (experimental). While the
  server is unreachable, rows read `stale` in place of `active` or `closed`, an empty list says
  it is from the last read, and the list is read again when the server is back.
