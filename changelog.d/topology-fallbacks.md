---
section: Fixed
---

- Live topology (`/topology/`): in a browser without WebGL the page no longer goes blank. It opens
  on the Table view with a plain notice, and the Cluster, Call-graph and 3D views are disabled
  with the reason. With WebGL the page is unchanged.
- Live topology (`/topology/`): on a server started without `--topology` the page no longer ends
  in a bare "HTTP 404". It says live topology is not enabled on this server and gives the command
  that enables it, `nova serve --experimental --topology`.
