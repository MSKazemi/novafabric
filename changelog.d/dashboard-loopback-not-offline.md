---
section: Fixed
---

- **The dashboard works on a machine with only loopback.** It no longer reads the browser's
  offline flag, which is set there: data loads, panels poll and the live stream opens against its
  own `nova serve`. It says a server is unreachable only when requests to it fail.
  Two labels change with this: a failing refresh of a polled panel now reads "update failed", and
  "offline" appears only on the Runs list, after its live stream has been down for 30 s.
