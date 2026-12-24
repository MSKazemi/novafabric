---
section: Fixed
---

- **The live topology view draws graphs of 500 nodes and more again** (experimental). The layout
  needed SciPy from 500 nodes on, which NovaFabric does not install, so every cluster was put on one
  point and the 3D view got no snapshot. The server now lays out the clusters instead of every node,
  the same graph always gets the same layout, and a failed layout or grouping is named in the
  response (`X-Nova-Topology-Problem`) and in the viewer.
