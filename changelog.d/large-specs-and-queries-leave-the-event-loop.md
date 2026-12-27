---
section: Fixed
---

- **A large asset spec or query document no longer stops the servers from answering other
  requests.** `POST /v0/assets` of `nova server` parsed and registered a spec of several
  megabytes while every other request waited, and so did `POST /api/query` of `nova serve` with
  a large query. Both now do that work in a separate thread, one at a time, as do the two
  registration routes of `nova serve` when they write the parsed spec to the registry.
