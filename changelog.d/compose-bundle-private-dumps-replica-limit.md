---
section: Changed
---

- **The Compose bundle's upgrade steps write database dumps readable by you only**, and the
  install steps keep the data directory in `.env`, so a later run from another shell or with
  `sudo` does not start on an empty one. An
  existing installation has no such line: add `NOVA_DATA_DIR=<your data directory>` to `.env`
  yourself.
- **The Helm chart refuses `replicaCount` above 1.** One pod owns the data volume and its SQLite
  registry, as the documentation already said. If your values set more, set it to 1 before you
  upgrade.
