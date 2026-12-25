---
section: Added
---

- **The Incidents tab shows the full record of one incident and every reporting deadline
  (experimental).** What `nova incident status <id>` prints is now on a screen: the record's
  fields and one row per Art. 73 deadline with its basis and state, not only the nearest
  deadline. A row's **Triage** button opens it, and a new **Incident id** field opens it for any
  incident, also one the list of the newest incidents does not hold (so does a link with
  `?incident=<id>`, which used to say only that the incident was not in the list). An unknown
  id and a refused token are each named, and nothing is opened. The section reads only.
  `nova incident status` is counted as on a screen in the command coverage.
