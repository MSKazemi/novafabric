---
section: Changed
---

- **A mocked replay whose network observation has a gap is no longer `faithful`** (experimental).
  When `network_observation_coverage` is `partial` or `none`, a live model call may have been
  made without being counted, so the fidelity verdict is now `not_compared`, with the new check
  `network_coverage` and a reason that names the gap; a real difference is still `diverged`.
  Before, such a run could read `faithful` and only `--require-faithful` refused it; that flag
  still exits `4`. **What to do:** if a replay changes from `faithful` to `not_compared`, read the
  reason. Make the call through a transport replay observes (an HTTP client on Python sockets), or
  run with `--hermetic` to block the network; that does not change the verdict. A script that
  treats every verdict other than `diverged` as a pass must check for `faithful`. Stored results
  keep the verdict they recorded: the dashboard shows a `faithful` with incomplete coverage with
  that coverage beside it, not as a pass, and `GET /api/runs/{run_id}/replayability` returns both.
