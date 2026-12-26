---
section: Fixed
---

- **The server's seal check says a seal was removed also when `unseal-record.json` cannot be used.**
  `POST /api/runs/{run_id}/verify` answered such a capsule as one that is only not verified, even
  when the NovaSeal log shows it was sealed. It now answers `tampered: true`.
