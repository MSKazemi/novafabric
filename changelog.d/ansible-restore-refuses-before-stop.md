---
section: Fixed
---

- **The Ansible role's `restore.yml` no longer stops the server for a restore that will be refused
  (experimental).** Without `novafabric_restore_force=true`, a non-empty home now ends the play before
  anything is copied or stopped. Before, `nova restore` refused after the stop and the service stayed
  down.
