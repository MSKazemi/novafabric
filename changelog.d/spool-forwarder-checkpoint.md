---
section: Fixed
---

- **Two spool forwarders on one directory no longer lose events (experimental).** The slower one could move
  `checkpoint.json` back, and events written after that were never sent. This happened when the nodes of a job
  shared one `NOVAFABRIC_SPOOL_BASE`. `novafabric-spool-forwarder` now locks the spool directory
  (`forwarder.lock`); a second one exits `4`, a new exit code, and sends nothing. Where the filesystem has no
  `flock`, it warns and runs without the lock, and still refuses to move the checkpoint back.
- **An event that ends in a carriage return no longer makes the forwarder lose the events after it (experimental).**
  In a segment of several events, the saved position came out one byte short for each such event. A restarted
  forwarder then took the rest of the segment for sent and deleted it. Events are now sent byte for byte, and a
  position an earlier version saved inside a line resumes at the start of that line.
