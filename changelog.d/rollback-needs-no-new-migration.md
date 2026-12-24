---
section: Changed
---

- **Going back to v0.122.0 needs more than reinstalling it.** This release adds a migration on the
  MetadataStore track (Postgres `v006`, SQLite `v002`), and the older `nova db upgrade`, which the
  Docker image, the Helm chart and the systemd unit run before the server, stops with `Can't locate
  revision`. The upgrade guide wrongly named only registry migrations. Its section 7 now has two
  tested ways back: restore the pre-upgrade backup with v0.122.0, or undo this one migration with
  the SQL given there. Install the older release **before** you restore: a newer `nova restore`
  migrates a Postgres database again. The Ansible rollback steps had the wrong order.
