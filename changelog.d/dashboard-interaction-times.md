---
section: Added
---

- **The browser gate reports how long three interactions take** (experimental): open a run, select an
  event and change the status filter, on mocked data with 100,000 runs and 5,000 events. The times are
  in the job summary with the machine and the browser named, and have no budget. `npm run test:perf`,
  which measures a real `nova serve`, now also times selecting an event, can run one part of the
  measurement (`-g "interactions|report"`), and with `--repeat-each` shows how far the runs are apart.
  The job summary does the same for repeated runs on mocked data, and
  [the dashboard guide](docs/dashboard.md#interaction-times-on-mocked-data) records three such runs. The times of three runs on a real
  server with 100,000 runs, on one machine, are in
  [the scale guide](docs/ops/dashboard-scale.md#interaction-times-on-a-real-server).
