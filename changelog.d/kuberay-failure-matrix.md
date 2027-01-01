---
section: Added
---

- **KubeRay example: a failure matrix, not yet run on a cluster (experimental).**
  `NOVA_RAYJOB_MATRIX=1 scripts/kuberay_rayjob_smoke.sh` adds a third RayJob for cut Ray Serve
  streams, receipt delay, and worker pods that are evicted or scaled down. A new test checks that
  the Ray adapters open no network connection when they write a capsule.
