---
section: Fixed
---

- **Parsing a large asset spec or query document no longer holds up other requests.**
  `POST /v0/assets` of `nova server`, the two registration routes and the spec validation of
  `nova serve`, and `POST /api/query` now parse in a separate thread, one spec and one query
  document at a time. Other requests can still wait for the rest of a large request, such as
  decoding its body, writing its temporary file, the registry write of a registration and
  building the answer.
