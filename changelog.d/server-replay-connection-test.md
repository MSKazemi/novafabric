---
section: Changed
---

- **The server replay tests now check the network boundary.** A test shows that a replayed
  command reaches its own loopback and not a listener on the server host. It runs where
  bubblewrap can start. No behaviour changed.
