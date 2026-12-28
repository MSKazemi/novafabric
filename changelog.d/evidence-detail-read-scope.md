---
section: Fixed
---

- **Evidence Bundle answers of `nova serve` follow the caller's scope.** Below `admin`,
  `GET /api/evidence/{bundle_id}` leaves hidden files (`.seal/` aside) out and says how many in the
  new `withheld_files` field, and the console shows the count. The verify results of a bundle and of
  a run, and the `seal_notes` of an export, write a hidden file as `(hidden file N)`. The download
  and its ticket also refuse a bundle whose run statement names a hidden file or cannot be read.
  `admin` and the CLI are as before. Experimental.
