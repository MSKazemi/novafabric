---
section: Fixed
---

- **Requests after a Postgres restart no longer fail with the connection pool on.** With
  `NOVAFABRIC_METADATA_DB_POOL=1`, each connection that Postgres had closed while idle failed one
  request. It is now checked, and replaced, before the request starts. A request cut off inside
  its transaction still fails and is not retried.
