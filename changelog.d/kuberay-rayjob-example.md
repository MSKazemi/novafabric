---
section: Added
---

- **An example that captures a KubeRay RayJob** (experimental): two Ray worker pods write Run Capsules
  to a volume, the Ray cluster is deleted, and the copied capsules are checked without a network. The pods run
  without root, added capabilities or a service account token. The check also prints what it does not cover,
  such as RayService and evicted workers. See [the guide](docs/integrations/kuberay-rayjob.md).
