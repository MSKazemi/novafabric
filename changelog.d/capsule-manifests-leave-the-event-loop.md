---
section: Fixed
---

- **Reading a capsule with a large manifest no longer stops the servers from answering.**
  `GET /v0/capsules/{run_id}` of `nova server`, and the run detail of a local `nova serve`, its
  run children, failure diagnosis, forensics timeline, safety case, trust radar and OpenLineage
  events now parse the manifest in a separate thread. Runs with a manifest over 256 KiB are
  taken one at a time, the others four at a time. Some other routes still parse the manifest on
  the event loop.
