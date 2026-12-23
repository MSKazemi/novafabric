---
section: Fixed
---

- **`nova lineage consume` acknowledges a message only after its edges are written (experimental).**
  A failed flush or a stopped consumer now leaves the messages for redelivery instead of losing the
  edges. Delivery is at-least-once, so a crash at the wrong moment can write an edge twice.
