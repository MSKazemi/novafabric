---
section: Fixed
---

- **A `pip install` now ships the capsule event schema and gives a usable install hint.**
  `schemas/capsule-event-v1.schema.json`, which the server's event-schema response says is shipped,
  was not in the wheel; it is now at `novafabric/schemas/`. The missing-`kuzu` message of the SPKG
  graph store names `pip install 'novafabric[spkg]'`, not only the checkout command.
