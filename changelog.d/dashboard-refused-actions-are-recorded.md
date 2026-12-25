---
section: Fixed
---

- **A refused or failed action in the dashboard is now recorded.** Some refusals and failures of
  asset, run, export and administration actions wrote no record in the dashboard audit log. Each now
  writes one, with the result `error` or `refused`. A call without `confirmed: true`, a request
  turned down before its route runs (no token, a body that is not JSON, a field of the wrong type)
  and a Compliance export of an unknown kind are still not recorded.
