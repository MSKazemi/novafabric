---
section: Added
---

- **Ray Serve: a digest of the model files, and a source for every joined fact** (experimental).
  `capture_request(model_files=...)` makes each replica process read the named files once, off the
  request path, and record their digest. It does not show which weights answered. The join report
  now says in `source_trust` where each recorded value came from.
