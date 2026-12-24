---
section: Fixed
---
- **Console: the found, focused or linked call of a long trace is in view** (works today). In the Waterfall and the
  Thread, "Find in trace" and the arrow and page keys scrolled the list, but the list itself could be partly outside
  the window, with the row in that part. The list is now brought into view with the row, and it is never taller than
  80 % of the window. A link to a call no longer loses it when the run's summary arrives.
