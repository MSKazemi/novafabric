---
section: Fixed
---

- **Disconnect in the dashboard also empties the browser's cache for the server.** Some polled
  reads may be kept by a browser for a few seconds of freshness, and stayed in its cache after the
  sign-out. The sign-out answer now asks the browser to drop them (experimental).
  A sign-in made in the same page right afterwards waits for that answer, five seconds at most.
