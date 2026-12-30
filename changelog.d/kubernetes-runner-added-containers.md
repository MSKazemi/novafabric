---
section: Fixed
---

- **Kubernetes runner: the workload's container is named when its output, capsule and image
  are read** (experimental). When a cluster added another container to the pod (a service mesh
  or a secrets agent), `kubectl logs` and `kubectl cp` named none, and the recorded image digest
  was that of whichever container was listed first. An added container that cannot start no
  longer ends the run as if the workload's could not.
