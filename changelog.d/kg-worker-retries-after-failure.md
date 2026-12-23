---
section: Changed
---

- **A failed knowledge-graph worker pauses the graph and tries again.** A worker that crashes, stops
  responding, cannot start or cannot open the store pauses the knowledge graph for 60 seconds, then
  doubles the pause up to an hour, without restarting the server. After five failures in a row the
  graph stays off until the server restarts, with the recovery steps in the log. A successful
  operation resets the count.
