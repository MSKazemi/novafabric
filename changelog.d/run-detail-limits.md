---
section: Changed
---

- **A shared `nova serve` also limits the run detail.** `GET /api/runs/{run_id}` answers **413** when
  a run exceeds the limits a comparison is held to: 100,000 model-call and tool-call records,
  60,000,000 bytes of record files, 2,400,000 parsed values or 100 levels of nesting, set with the
  `--max-diff-*` options or `NOVA_SERVE_MAX_DIFF_*` variables. **This is a change of default
  behaviour there:** such a run was sent before. With `limit` or `offset` the run is now read a line
  at a time and the limits count the page, so a run of up to ten times the byte limit can be read
  in pages. Bounded and paged reads run one at a time, off the event loop. A local loopback
  server has no default limit. A `capsule.yaml` over the manifest, value or depth limit is no
  longer read to find a run by the `run_id` inside it. The Diff tab shows the message when a run's records are refused
  (#270).
