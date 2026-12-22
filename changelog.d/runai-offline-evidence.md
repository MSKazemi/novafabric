---
section: Added
---

- **`nova evidence runai import` and `verify` (experimental).** Sign a derived statement about one
  workload from saved Run:ai workload and audit JSON exports, and check it offline. Records are
  linked by ID, tenant and cluster, never by name. Tested on synthetic data only; there is no
  connector. See [the guide](docs/ops/runai-offline-evidence.md)
  and [RFC-0005](docs/rfcs/RFC-0005-runai-offline-evidence-cli.md).
