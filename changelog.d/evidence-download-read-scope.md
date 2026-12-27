---
section: Fixed
---

- **The Evidence Bundle download of `nova serve` follows the caller's scope.** Below `admin`,
  `GET /api/evidence/{bundle_id}/download` and its ticket answer 403 for a bundle that holds hidden
  files (`.seal/` aside) or the recorded reason why a capsule was left unsealed, and for one that
  cannot be looked into. A signed bundle is never altered; other bundles, `admin` and the CLI are
  as before. Experimental.
