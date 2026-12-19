---
section: Changed
---

- **The release gate now requires the golden-capsule job, an image scan and a Helm install smoke**
  on the release commit, before the tag. The push of a release commit to `main` (a change to
  `pyproject.toml` or `docs/releases/`) starts the scan-only image run and the Helm smoke by itself
  (docs/release-process.md). No mandatory check is skipped any more; build integrity
  left the mandatory list because no job produces separate evidence for it (experimental).
