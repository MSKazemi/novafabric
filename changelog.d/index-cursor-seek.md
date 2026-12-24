---
section: Fixed
---

- **A page deep in the runs list costs no more than the first one.** The cursor of
  `GET /api/runs`, `GET /api/runs/search`, the run-history report and the server's capsule
  list said it went straight to its place in the index, but every page read past all the
  newer runs first, or read and sorted all the older ones. The run-history CSV, which
  reads page after page, therefore did work that grew with the square of the number of
  runs. The pages and their order are the same.
