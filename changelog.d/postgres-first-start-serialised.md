---
section: Fixed
---

- **Servers and init containers started together on a new Postgres database no longer fail.**
  `PostgresMetadataStore.bootstrap()` and the registry migrations (`nova db upgrade --track
  registry`) raced to create the same tables, and all but one could stop with a unique
  violation. They now take the advisory lock the MetadataStore migrations already take.
