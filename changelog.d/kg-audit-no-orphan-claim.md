---
section: Fixed
---

- **`nova kg audit` no longer says that it checks for orphaned edges** (works today). It never
  counted them, and the graph store does not let an edge exist without both of its nodes. The
  help, the CLI reference and the console's audit panel now name only what is computed.

- **`nova kg audit` now counts and checks the `USES_SERVER` and `ATTRIBUTED_TOOL` edges** (works
  today). It left both out, so one of them with a call count of zero passed the audit. The command
  and `GET /v1/kg/audit` report two more edge counts and two more entries in
  `zero_call_count_edges`, and the console's edge total includes them.
