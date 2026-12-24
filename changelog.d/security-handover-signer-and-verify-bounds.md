---
section: Security
---

- **Bundle verification in `nova serve` and the MCP `verify_bundle` tool checks the declared size
  limits before it inflates anything**, and every verifier stops inflating a member at its declared
  size. A member compressed with anything but deflate is no longer read; no builder writes one, and
  such a bundle already failed.
- **A bundle that lists more than 20,000 attestations, or names a certificate or signature file over
  64 KiB, no longer verifies.** The offline browser verifier applies the same rules.
- **A bundle that lists an attestation path twice no longer verifies**, and both verifiers read the
  capsule copy once however many attestations sign it.
- **The offline browser verifier now fails bundles `nova verify` fails** (experimental): a
  `derived/` file that no run statement signs as carried, a bundle with no signed run statement, and
  a redaction or energy statement that does not match its file. A page from an earlier release can
  answer PASSED on such a bundle: check those with `nova verify`.
- **A certificate inside a bundle must be one PEM public key and nothing else** (the final newline
  may be missing), in both verifiers. NovaFabric has always written it this way.
- **The timestamp check, the dashboard's evidence detail and the retention export no longer inflate
  a member that is neither stored nor deflated**, and the ZIP layout scan stops at the first members
  that overlap.
