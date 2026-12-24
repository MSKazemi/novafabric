---
section: Fixed
---

- **A `--runner kubernetes` capsule now says that model and tool calls were not captured.** The
  warning was only on stderr, so `capsule.yaml` showed `model_call_count: 0` and `status: success`
  with nothing to tell them apart from a run that made no calls. It now carries
  `metadata.wire_capture: unavailable` and `metadata.wire_capture_reason`, and
  `metadata.in_pod_capsule_sync: failed` when the in-pod capsule could not be copied back.
  In-pod capture itself is not implemented yet; existing capsules are not changed.
