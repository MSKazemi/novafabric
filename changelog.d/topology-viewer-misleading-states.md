---
section: Fixed
---

- **The live topology viewer no longer presents unread, stale or partial data as current** (takes
  effect when the viewer bundle is next rebuilt). A cluster list that is loading or failed to load is
  not shown as empty or "0 clusters"; a dropped live stream is announced; a reopened 3D view loads the
  window the time slider points at; a failed cluster-edges read reports its HTTP status. To keep the
  page responsive, the table and treemap draw at most 500 clusters and the 3D view at most 2000 nodes,
  and each says when it has left some out.
