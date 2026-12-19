---
section: Changed
---

- **The release gate now requires the golden-capsule job, an image scan and a Helm install smoke**
  on the release commit, before the tag. Start `release-image.yml` and `helm-kind.yml` from `main`
  before tagging (docs/release-process.md). No mandatory check is skipped any more; build integrity
  left the mandatory list because no job produces separate evidence for it (experimental).
