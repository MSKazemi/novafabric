---
section: Fixed
---

- **The capture level and the wire-response switch are fixed when a run starts.** Capture hooks
  read `NOVA_CAPTURE_LEVEL` and `NOVAFABRIC_CAPTURE_WIRE_RESPONSES` at different times, some at
  every call, so code in the captured workload that changed either one mid-run changed what the
  rest of the run stored. Every hook now uses the values the run started with. A new Python
  process started by the workload still reads them as it starts.
