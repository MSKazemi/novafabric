---
section: Fixed
---
- `nova export-evidence` no longer crashes on an empty or incomplete
  `redaction-proof.json`. It names the unusable proof, writes no bundle and
  exits 2; the export API routes answer 422.
