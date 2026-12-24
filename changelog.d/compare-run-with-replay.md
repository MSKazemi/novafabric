---
section: Added
---

- **Open the comparison of a run and its replay from the replay result** (experimental): in the
  dashboard's Replay workspace, a recorded mocked or intervention replay links to the Diff tab with
  both runs filled in. When there is no comparison to open, the view says why. `GET /api/diff` and
  `GET /api/runs/{run_id}` now find a replay in `$NOVAFABRIC_HOME/replays` by its `replay_id` when
  its run is in the server's store, and each entry of `recorded_replays` has a new `comparison`
  field. `nova replay` ends with the `nova diff` command that compares the two. A comparison that is
  refused as too large or busy says how to give `nova diff` the replay by its path.
