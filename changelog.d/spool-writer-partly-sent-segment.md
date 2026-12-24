---
section: Fixed
---

- **A full spool no longer deletes a segment that was sent only in part (experimental).** The Python writer and
  `nova capture --emit-spool` evicted every segment up to the forwarder's position, including the one the forwarder
  was still sending, and its remaining events were lost. This needs a segment with several events, which NovaFabric's
  own writers do not produce.
- **The spool forwarder no longer skips events it cannot be sure were sent (experimental).** It took a segment it
  could not open for sent when its position was inside it, and it took every event for sent when `checkpoint.json`
  held no sequence. It now stops at the segment with exit `1`, and reads from the start of the spool.
