---
section: Changed
---

- **The Trace view opens a long run on its first records** (experimental): it loads 1,000 model calls,
  tool calls and spans each, says how many of how many are shown, and reads 2,000 more of each with
  **Load more**. The focused row, the selected call and the search text are kept. Counts, the search and
  **Jump to first failure** say when they cover only the loaded calls.
- **A link to a call that is not loaded yet reads on until it is there** (experimental), up to 50,000
  records of each kind. Before, a link past the first 10,000 said the event was not among the loaded ones.
