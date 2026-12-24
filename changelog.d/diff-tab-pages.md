---
section: Changed
---

- **The Diff tab reads very long comparisons in parts (experimental).** It asks `GET /api/diff` and
  `GET /api/runs/{id}` for the first 2,000 calls of each kind instead of all of them. When there are
  more, it says `First 2,000 of N model calls shown` and reads further parts only on **Load more**. The
  verdict, the counts and the first divergence stay those of the whole comparison, and the tab says how
  many differences **Next difference** does not reach yet. A trace is compared only once all its spans are
  loaded. A stream is not called unchanged while calls that could not be compared are not loaded, and with
  several runs each table says how many differences are not in it yet. Runs with fewer calls and spans look
  as before.
