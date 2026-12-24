---
section: Fixed
---

- **`nova backup create` in the dashboard container now includes the capsules.** The Compose stacks
  and the Helm chart's `mode: dashboard` keep capsules in `/data/capsules` but did not set
  `NOVAFABRIC_CAPSULE_DIR`, so a backup taken there was written without them. After upgrading, take a
  new backup: earlier sets made inside these containers may hold no capsules.
- **The JanusGraph chart keeps its volume on `helm uninstall` and can be upgraded.** The PVC now
  carries `helm.sh/resource-policy: keep` (`persistence.keepOnUninstall: false` turns that off), and
  the Deployment uses `Recreate`, so an upgrade no longer starts a second pod on the same volume.
