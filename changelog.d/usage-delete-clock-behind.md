---
section: Fixed
---

- **A capsule delete is never booked in a month before its upload.** With several servers, one whose
  clock was a month behind could book the delete first. Once that month's ledger rows were pruned
  the delete was forgotten, so a second upload of the capsule was not counted, or a second delete
  was subtracted twice. The delete is now booked in the upload's month at the earliest.
