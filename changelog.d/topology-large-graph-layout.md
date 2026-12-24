---
section: Fixed
---

- **The live topology view draws graphs of 500 nodes and more again.** The layout needed SciPy from
  500 nodes on, which NovaFabric does not install, so every cluster was put on one point and the 3D
  view got no snapshot; only the server log said so. The server now lays out the clusters instead of
  every node: no two share a place, and the same graph always gets the same layout. Nodes that
  arrived while the graph was being grouped are no longer left out, and a refresh of 1,000 nodes
  stores its result in well under a second instead of many. When a layout or a grouping fails, the
  response names it (`X-Nova-Topology-Problem`), and the viewer says it once its bundle is rebuilt.
  That viewer also keeps the members of an expanded cluster inside their own area, where they used
  to push all other clusters onto one dot.
