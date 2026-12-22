---
section: Fixed
---

- **The dashboard server keeps answering while attack path and blast radius run.** `POST /api/kg/attack-path` and `POST /api/kg/blast-radius` build their temporary graph off the event loop, one at a time. The [dashboard guide](docs/dashboard.md) now states the risk of opening the Topology view of another origin without `noopener`.
