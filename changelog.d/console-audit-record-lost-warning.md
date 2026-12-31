---
section: Fixed
---

- **Console: an answer that says its audit record was not written now warns.** A recorded
  action adds `audit_recorded: false` to its answer when it could not write the record. Only
  the Holds tab and the erasure panels said so. A warning at the top of the page now names the
  request, whichever action it was, and stays until dismissed. A request refused with only an
  error message carries no such field; the server log names its lost record.
