---
section: Security
---

- **The knowledge graph's reader of capsule ZIPs now limits the records of an event file (works
  today).** `CapsuleEventConsumer.iter_from_directory` (Python only) leaves out a whole event file of
  more than 100,000 lines, or of more than one line for every 8 bytes of the ZIP file where that is
  more, and names it in a warning. **To upgrade:** unpack a capsule that is named and ingest its
  directory with `nova kg ingest`.
