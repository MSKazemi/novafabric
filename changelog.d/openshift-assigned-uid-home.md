---
section: Fixed
---

- **Container image and Helm chart under a platform-assigned UID (OpenShift).** The image's new
  `/home/nova` is readable by group 0, so `nova server start` no longer exits with
  `PermissionError` there. `values-openshift.yaml` (experimental, not validated on a real
  OpenShift cluster) sets `LOGNAME`, so a UID with no passwd entry still has a user name.
