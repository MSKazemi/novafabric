---
section: Deprecated
---

- **`?token=` on the four stream routes of `nova serve`** (`/api/runs/stream`, `/metrics/stream`,
  `/topology/stream`, `/api/tv5/ws`). It is accepted for one more release and logs a warning; use a
  stream ticket, or the `Authorization` header where the client can set one.
