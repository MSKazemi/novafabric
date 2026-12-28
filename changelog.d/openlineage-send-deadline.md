---
section: Fixed
---

- **A slow OpenLineage endpoint no longer holds up a capture.** The 5 second timeout applied to each
  read from the endpoint, not to the whole request, so `nova capture` with `OPENLINEAGE_URL` set could
  wait before it ran the command, or after it. Each POST now has a total deadline of 5 seconds, also
  in `nova lineage emit-openlineage`, and after a missed one the `COMPLETE` event of the same capture
  gets 1 second. A missed deadline is a warning in a capture and exit `1` in `emit-openlineage`.
  Resolving the host name, and connecting to a name with several addresses, can still take longer.
  The same deadline of the maker-checker bypass webhook now also holds through an HTTPS proxy.
