---
section: Fixed
---

- **`nova server` builds and checks an evidence bundle on every export request.** A second
  `POST /v0/evidence` for a run returned the first bundle without reading the request or the capsule,
  so `require_seal` was ignored and a capsule redacted or changed since was not exported again. The
  earlier `bundle_id` of that run now answers `404`.
  Bundles are built off the event loop, one per run and two at a time, so other requests are
  answered while an export runs.
