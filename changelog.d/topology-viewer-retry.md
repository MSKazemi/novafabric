---
section: Fixed
---

- **The live topology viewer marks an old or incomplete graph and lets you retry** (experimental). A
  failed first load no longer replaces the whole page; a failed reload keeps the last graph, table
  or treemap and says that it may not match the server; clusters whose links could not be read are
  shown and marked as incomplete. Each case has a Retry button, and so do the 3D view's failed reads
  and closed live connection. The graph is also read again when the server regroups the clusters,
  which used to leave it empty, and when a dropped stream reconnects.
