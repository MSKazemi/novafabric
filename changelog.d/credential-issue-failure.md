---
section: Fixed
---

- **`nova server` leaves nothing behind when a new credential cannot be issued** (experimental). A
  service account whose token could not be issued stayed enabled and was in no audit log. It is now
  removed, so its name can be used again, and both audit logs record the failure. If it cannot be
  removed, the hash-chained log records it as created, with the error, and the server log says how
  to disable it. A failed API key rotation could leave a second key that nobody had the secret of;
  a rotation through the server now changes both keys or neither. Accounts and keys left by earlier failures are not
  cleaned up: review `GET /v0/service-accounts` and `GET /v0/api-keys`.
