---
section: Fixed
---

- **The credential re-check of an open `novafabric server` event stream can no longer stall the
  server.** It reads the registry database, which it did on the event loop that serves every other
  request. It now runs in a worker thread and has a 5 second limit: a re-check that does not answer
  in time is a failed one and ends the stream, as a refusal does (the server logs "re-check timed
  out"). At most 4 such threads exist at once, so a stalled database cannot pile up threads or use
  up the ones the other endpoints need; a re-check that finds them all busy ends the stream too.
  When a stream ends is otherwise unchanged. The dashboard documentation now says to connect only
  to a server you trust to serve the topology view.
