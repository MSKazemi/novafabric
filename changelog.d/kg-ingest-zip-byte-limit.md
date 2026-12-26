---
section: Security
---

- **The knowledge graph's reader of capsule ZIPs now limits how much one archive unpacks to (works today).**
  `CapsuleEventConsumer.iter_from_directory` (Python only) reads nothing of a capsule ZIP whose event files unpack
  to more than 1 GiB together, and names the archive, its size and the limit in a warning. Other capsules in the
  directory are still read. `nova kg ingest` reads capsule directories and is not affected. **To upgrade:** unpack a
  capsule that is named and ingest its directory with `nova kg ingest`.
