---
section: Added
---

- **Three faults for the KubeRay example** (experimental; run once on a one-node kind cluster): a second RayJob writes to a
  read-only and to a full capsule store, and loses a worker pod during a task. An offline check passes only if
  every task returned its result and the report on the attempts shows every loss. See
  [the guide](docs/integrations/kuberay-rayjob.md#three-faults).
