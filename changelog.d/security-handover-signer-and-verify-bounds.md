---
section: Security
---

- **`nova incident handover` now says who signed each bundle, and applies your evidence trust
  list** (experimental). With a list, a bundle signed by another key is refused. Without one,
  the signed handover marks each bundle and run `unanchored` and the command warns. Each bundle
  entry also carries the signer fingerprints and seal notes.
- **Bundle verification in `nova serve` and the MCP `verify_bundle` tool checks the declared
  size limits before it inflates anything**, and every verifier stops inflating a member at
  its declared size. A member compressed with anything but deflate is no longer read; no
  builder writes one, and such a bundle already failed.
- **A bundle that lists more than 20,000 attestations, or names a certificate or signature file
  over 64 KiB, no longer verifies.** The offline browser verifier applies the same rules.
- **A bundle that lists an attestation path twice no longer verifies**, and the verifier reads
  the capsule copy once however many attestations sign it.
- **An imported NeMo Relay target name is redacted before its length is judged** (experimental).
  A value that is not shaped like a name is left out, and the record says
  `details.target_name_withheld`. Capsules already imported are unchanged.
