---
section: Fixed
---

- **Console: an erasure without an audit record is now said.** When the server answered an
  erasure with `audit_recorded: false`, a refused or held one included, the erasure panels
  showed nothing about it. Both now warn that the record was not written and whether to repeat
  the request: a held, deferred or failed request erased nothing and has to be sent again.
