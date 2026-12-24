---
section: Fixed
---

- **A plain `docker run` keeps its audit log, trust keyring and saved views.** The image set no
  path for these three, so they were in the container and gone when it was replaced. It now sets
  `NOVAFABRIC_AUDIT_LOG_PATH`, `NOVAFABRIC_KEYRING_DIR` and `NOVAFABRIC_VIEWS_DIR` to paths under
  `/data/nova`, as the Compose files do; Compose, Helm and `-e` still win. A user id assigned by
  the platform (group 0) can now write a new data volume. If an older home, audit log or keyring
  is still mounted at the old place, the container says at every start which one it uses and
  where the older one is, and leaves it alone
  ([upgrade note](docs/ops/upgrade-guide.md#54-a-container-started-with-docker-run-home-audit-log-and-keyring)).
