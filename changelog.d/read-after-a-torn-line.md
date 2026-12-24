---
section: Fixed
---

- **One damaged line no longer makes the whole audit log unreadable.** `nova policy explain`, the chain-of-custody
  export and the finance retention report now read every valid entry and name the damage: `policy explain` warns
  with the line number, the retention report stays partial, and chain verification still fails on that line.
- **The bypass-notification file, the OpenLineage file, the dashboard token store and the audit-log follow file no
  longer join a new record to a partial line** left by an interrupted write.
