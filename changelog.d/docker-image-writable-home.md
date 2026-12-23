---
section: Fixed
---

- **The container image now works with a plain `docker run`.** Its user `nova` had no home
  directory and the image set no `NOVAFABRIC_HOME`. It now has a writable `/home/nova` and sets
  `NOVAFABRIC_HOME=/data/nova`, a volume, as the Compose files and the Helm chart already do.
  If you mounted a volume at `/home/nova/.novafabric`, mount it at `/data/nova` instead.
