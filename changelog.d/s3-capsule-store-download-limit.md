---
section: Added
---

- **The experimental S3 capsule store now limits concurrent downloads.** A get, evidence export or
  seal verification beyond `capsule_store.max_concurrent_downloads` (default 16 per server process,
  `NOVAFABRIC_SERVER_CAPSULE_STORE_MAX_CONCURRENT_DOWNLOADS`) is answered `503 server_busy` with
  `Retry-After`. Before, there was no limit. The filesystem store is unchanged.
