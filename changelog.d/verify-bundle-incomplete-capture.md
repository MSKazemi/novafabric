---
section: Security
---

- **`nova verify` no longer passes an Evidence Bundle holding a capsule whose capture stopped part
  way.** As for the capsule directory, a `metadata.capture_incomplete` marker, in the bundle's
  `capsule.yaml` or signed manifest, now exits `1`: the text report prints `Capture finished: FAIL`
  and `incomplete capsule`, and `--json` gives `"valid": false, "capture_incomplete": true` with the
  capsule copy named under `errors`. `POST /api/evidence/{bundle_id}/verify` and the other commands
  that require a bundle to verify give the same verdict. Exporting such a capsule still works.
  The offline browser verifier makes the same check, and answers NOT VERIFIED for a `capsule.yaml`
  written in a form it does not read. v0.122.0 and earlier releases pass such a bundle.
