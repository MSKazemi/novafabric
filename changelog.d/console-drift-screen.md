---
section: Added
---

- **The console has a Drift view** (experimental): **Diff → Check for drift**, or **Diff › Drift** in
  the command palette. It lists the drift alerts the server has recorded and writes the
  `nova drift` lines that compare two runs, two periods or low-scoring runs, to copy. The server
  computes no drift, and an empty list is not reported as "no drift". No new server route.
