---
section: Fixed
---

- **Two databases of one new Postgres server can be set up at the same time.** Both create the
  roles `novafabric_app` and `novafabric_migrator`, which belong to the whole server, and the
  second one failed. It now uses the roles the first one created.
