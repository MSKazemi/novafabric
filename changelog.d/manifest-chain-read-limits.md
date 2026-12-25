---
section: Security
---

- **The manifest chain view has limits.** `GET /api/storage/manifest-chain` runs four reads at a time and
  answers the next with 429. A read stops at a time limit and says so (`timed_out`), also when the store
  sends its answer a few bytes at a time (the `worm-s3` and `scale` extras now require `urllib3` 2.3), and it uses shorter store timeouts than a writer does. An object that the store refuses is counted as unreadable and no longer
  blanks the view. The documentation now says who can see the chain entries.
