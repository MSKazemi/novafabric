---
section: Changed
---

- **The Alerts and Incidents tabs show what state is actually known.** An incident reads *active*
  (open or reported), *closed* or *unknown*; closed is not called resolved. An alert reads *unknown*,
  because the alerts feed reports no active or resolved state. Rows kept after a failed refresh read
  *stale* (the Incidents tab used to drop them), a list the server did not return in full is marked
  *incomplete*, and a refused Incidents refresh removes the rows. A closed incident is shown as filed
  only when its history records that it was marked reported. After a failed or refused Incidents
  read the sidebar shows no open count, and a late answer to an older read is ignored.
