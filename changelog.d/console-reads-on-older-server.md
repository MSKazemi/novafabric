---
section: Fixed
---

- **The console no longer asks a much older server for console reads.** Connected to a server from
  before dashboard API contract 1.9, the Eval view called a read route that server does not have and
  got HTTP 405. It now says the operations are not available.
