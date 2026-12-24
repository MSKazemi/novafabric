---
section: Fixed
---

- **An input recorded more than once by a run is now one `consumed` lineage edge.** Its `edge_id` is derived from
  the run, the asset and the status at consumption, so writing it again adds nothing. JanusGraph no longer appends
  an edge whose `edge_id` it already holds, and the Kuzu scale consumer no longer appends a stored `CONSUMED_BY`
  pair on redelivery. No stored data is rewritten: running `nova lineage import` on a capsule again collapses its
  duplicates in the SQLite index; rows written earlier to other backends stay.
