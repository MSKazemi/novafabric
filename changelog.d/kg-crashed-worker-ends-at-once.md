---
section: Fixed
---

- **A crashed knowledge-graph worker ends at once where core dumps are on.** Kuzu reserves 8 TiB
  of address space, and the kernel walked all of it for the core file. That took minutes, so
  `nova serve` reported the crash as a worker that did not respond, paused the graph, and dropped a
  write that had finished. The worker now keeps its memory out of core files, which also keeps
  graph content out of them.
