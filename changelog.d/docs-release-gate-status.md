---
section: Fixed
---

- **The docs say which release steps have run.** The release process, CI, release manifest, release verdict
  and operator playbook pages still said that no tag run had executed the image gate, the release gate or the
  chart signature check. They now name the runs that did, and what no run has shown yet. The CI page
  lists all eight workflows whose checks block a release, and the chart README says that CI does not
  install the chart with `values-production.yaml`.
