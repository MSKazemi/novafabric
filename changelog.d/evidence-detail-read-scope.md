---
section: Fixed
---

- **The Evidence Bundle detail of `nova serve` follows the caller's scope.** Below `admin`,
  `GET /api/evidence/{bundle_id}` leaves hidden files (`.seal/` aside) out of its file list,
  manifest, run statement and `unsigned_members`, and says how many in the new `withheld_files`
  field; the signed envelope is empty when it names one. The console shows the count. `admin` and
  the CLI are as before. Experimental.
