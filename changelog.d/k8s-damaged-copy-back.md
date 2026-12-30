---
section: Fixed
---

- **Kubernetes runner: a damaged copy back is recorded** (experimental). When the capsule
  copied back from the pod holds a record that cannot be read, `capsule.yaml` now says
  `metadata.in_pod_capsule_sync: damaged` and the captured stderr says so. Before, such a
  run carried no mark of it in the manifest.
