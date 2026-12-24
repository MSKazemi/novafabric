---
section: Fixed
---

- **The live topology view no longer fails while it is being refreshed.** The dashboard read the
  cluster store over the connection that the background refresh was writing with, so a request in
  that moment ended in an error 500 or mixed two results. Each read now has its own cursor and sees
  the last complete layer.
