---
section: Fixed
---

- **The single-host Ansible role now backs up kept data before a reinstall migrates it (experimental).**
  After `uninstall.yml`, or after a failed pip run, there was no installed release to back up with,
  so installing a different `novafabric_version` migrated the data with no backup set. The role now
  takes one with the newly installed release, before any migration, unless
  `novafabric_backup_before_upgrade` is `false`.
