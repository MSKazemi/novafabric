---
section: Fixed
---

- **The dashboard audit log records refused approve and unregister calls.**
  `POST /api/assets/{asset_id}/approve` and `DELETE /api/assets/{name}/{version}` logged only the calls
  that succeeded. A refused or failed one is now logged with `result: error` and the reason, as promote
  and rollback already were.
