---
section: Changed
---

- **The Trace view opens runs with thousands of calls without drawing every one** (experimental). With more than
  200 rows, the Waterfall and the Thread draw only the rows in view. The list is one Tab stop with
  arrow keys, `Page Up`/`Page Down`, `Home` and `End`; a **Find in trace** box searches every row,
  which the browser's own find no longer can; screen readers hear each row's place in the whole
  list; and links, the shared selection and **Jump to first failure** still reach any call.
  Shorter traces look and work as before, and the Swimlane still draws every bar.
