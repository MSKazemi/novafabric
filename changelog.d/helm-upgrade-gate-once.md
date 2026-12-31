---
section: Fixed
---
- The Helm chart no longer refuses every `helm upgrade` without `upgradeAcknowledged: true`. It
  asks only when the running Deployment is not labelled with chart 0.102.0 or newer, or cannot be
  read (`helm template`, a client-side dry run).
