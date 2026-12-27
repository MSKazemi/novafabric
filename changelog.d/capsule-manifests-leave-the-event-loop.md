---
section: Fixed
---

- **Several capsule reads now parse the manifest off the event loop.** These are
  `GET /v0/capsules/{run_id}` of `nova server`, and the run detail of a local `nova serve`, its
  run children, failure diagnosis, forensics timeline, safety case, trust radar and OpenLineage
  events. Runs with a manifest over 256 KiB are taken one at a time, so one large run can wait
  for another; the others are taken four at a time. A request that would wait behind 8 others
  for a large manifest, or 64 for the others, is answered 503 with `Retry-After`. In one
  measurement with a 16 MiB manifest, the capsule read, the run detail, the forensics timeline
  and the run children held other requests for up to 2.7 s, against 140 to 144 s before; the
  reads themselves took 286 to 292 s, against 285 to 288 s. Some other routes still parse the
  manifest on the event loop, and so do these when a run is asked for by a manifest `run_id`
  that differs from its directory name.
