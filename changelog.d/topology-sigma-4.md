---
section: Changed
---

- Live topology viewer (`/topology/`): the Cluster and Call-graph views now draw with sigma 4
  (4.1.2, MIT). The views, their controls and the WebGL-absent fallback behave as before. The
  viewer's dependency range is `^4.1.2`, so a later major version cannot arrive unreviewed.
  The viewer bundle shipped with `nova serve` is rebuilt at release time.
