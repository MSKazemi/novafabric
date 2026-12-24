---
section: Fixed
---

- **`GET /v0/capsules` answers while its index is locked.** With several workers writing, the list
  could fail with a 500 (`database is locked`), because it updates its SQLite index before it reads
  it, also with `--backend postgres`. It now brings a private copy up to date when the index cannot
  be written, so the page and `total` still cover every stored capsule. With the S3 capsule store, a
  locked index can no longer make a good capsule show as `unreadable`.
