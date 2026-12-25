---
section: Fixed
---

- **The live topology graph is right when you come back to it from the Treemap, Table or 3D view.** While
  another view was open, each live change and each window resize made the hidden graph fail with
  "Container has no width". When the server regrouped the clusters meanwhile, the reload stopped half
  way and the graph came back empty. A hidden graph is now neither resized nor drawn; when it is
  shown it has the newest data, at the current window size. After the Call-graph view, the Cluster
  view no longer puts clusters that were read again at the places of the old ones.
