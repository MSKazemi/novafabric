---
section: Fixed
---

- **`nova serve` no longer ends with a segmentation fault because of the knowledge graph.** It
  held one KuzuDB store open while opening the same file again, on the next auto-ingest tick or
  for a KG request, which KuzuDB does not support. All operations on the graph store now run one
  at a time in a worker process. If that process dies or the store cannot be opened, the graph is disabled with
  one log message, the KG routes answer `503` with the reason, and the server keeps serving. A store already damaged stays damaged: the
  [recovery steps](docs/cli-reference.md) move it aside and rebuild the graph from your capsules.
