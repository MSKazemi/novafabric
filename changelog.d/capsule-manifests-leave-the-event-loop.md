---
section: Fixed
---

- **Several capsule reads now parse the manifest off the event loop.** These are
  `GET /v0/capsules/{run_id}` of `nova server`, and the run detail of a local `nova serve`, its
  run children, failure diagnosis, forensics timeline, safety case, trust radar and OpenLineage
  events. Runs with a manifest over 256 KiB are taken one at a time, so one large run can wait
  for another; the others are taken four at a time. When 8 requests already wait, the
  next is answered 503 with `Retry-After`; the queue is shared by all callers. In one
  measurement with a 16 MiB manifest, the capsule read, the run detail, the forensics timeline
  and the run children held other requests for up to 2.7 s, against 140 to 144 s before; both
  were measured with the pure-Python YAML parser. With the faster read of large manifests in
  this release, the reads of a 16 MiB plain ASCII manifest took 7.1 to 7.8 s. Manifests that
  the faster read does not take (not printable ASCII, or with anchors, aliases, tags or block
  scalars, for example) stay as slow as before. Some other routes
  still parse the manifest on the event loop, and so do these when a run is asked for by a
  manifest `run_id` that differs from its directory name.
