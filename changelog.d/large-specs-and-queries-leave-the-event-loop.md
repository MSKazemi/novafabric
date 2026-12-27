---
section: Fixed
---

- **A large asset spec or query document is now parsed off the event loop.** `POST /v0/assets`
  of `nova server`, the two registration routes and the spec validation of `nova serve`, and
  `POST /api/query` parse in a separate thread, one spec and one query document at a time, so
  other requests no longer wait for the whole parse. Large requests can still hold them for
  seconds: in one measurement, registering a 16 MiB spec held them for up to 2.7 s, and
  registering a spec with 100,000 dependencies for 4.0 s, as the registry write stays on the
  event loop.
