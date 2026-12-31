---
section: Fixed
---

- **Console: every action whose audit record was not written now warns.** A recorded action
  answers `audit_recorded: false` when the server acted, or refused, and could not write the
  record. Only the Holds tab and the erasure panels said so. A warning at the top of the page
  now names the request, whichever action it was, and stays until dismissed.
