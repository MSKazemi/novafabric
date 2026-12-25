---
section: Fixed
---

- **Many `GET /v0/capsules` at once on `nova server` no longer block each other on the runs index.**
  Each request used to bring the SQLite index up to date for itself, so requests arriving together
  wrote the same rows until some gave up after the five-second busy timeout with `database is locked`.
  Requests in one server process now share that work, and a request still lists every capsule stored
  before it arrived. Uploads take turns writing their index row, so a steady stream of them no longer
  holds the list back.
