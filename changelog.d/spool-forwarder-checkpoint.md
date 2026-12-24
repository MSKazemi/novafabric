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
- **A job-end spool drain that is cut short now keeps its progress (experimental).** The forwarder saved its
  position only after a whole pass of up to 1000 events. At 50 ms per acknowledgement a pass takes 50 s, which is
  when the Slurm epilog kills the drain, so every drain sent the same events and none got further. The position is
  now saved about once a second.
- **The spool forwarder can now drain a spool that filled its disk (experimental).** The position could not be
  saved, so nothing was deleted and every restart sent the same events again. The forwarder now deletes segments
  the stream has already acknowledged first, and tries again. If that frees nothing, it still exits `1`.
