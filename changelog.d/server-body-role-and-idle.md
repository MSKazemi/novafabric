---
section: Changed
---
- **`nova server` checks the caller's role before reading a request body** (experimental). A caller the route does not allow gets the same `403` as before, now without its upload being received and counted against the [request-body totals](docs/operator-guide.md#request-bodies-in-hand-nova-server). A request that holds part of a total and then sends nothing for 60 seconds is answered `503 body_stalled` and gives the room back. `nova serve` answers a stalled body with `503` too, when it counts request bodies.
