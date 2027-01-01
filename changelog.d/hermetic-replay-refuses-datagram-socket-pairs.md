---
section: Security
---
- The Landlock backend of `nova replay --hermetic` (experimental) now refuses Unix datagram
  socket pairs. Only connected stream and sequential-packet pairs are allowed.
