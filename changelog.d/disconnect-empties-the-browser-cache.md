---
section: Fixed
---

- **Disconnect in the dashboard also asks the browser to empty its cache for the server.** Some
  polled reads may be kept by a browser for a few seconds of freshness, and stayed in its cache
  after the sign-out. A successful sign-out answer now asks the browser to drop them
  (experimental). Browsers honour that only over HTTPS or on `localhost` and `127.0.0.1`
  (Firefox from version 138), and a refused sign-out (403) does not ask.
  A sign-in made in the same page right afterwards waits for that answer, five seconds at most.
