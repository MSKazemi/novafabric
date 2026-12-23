---
section: Security
---

- **`verify_signed_statement` (experimental) now compares every signed claim with the supplied bundle.**
  A statement whose `bundle_id`, `subjects`, `bundle_signer_fingerprints` or `bundle_members_signed`
  differs from the bundle's, or is missing, is refused; before, only the file digest and manifest hash
  were compared, so such a statement signed by a trusted key was reported as checked.
