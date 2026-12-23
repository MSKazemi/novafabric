---
section: Fixed
---

- **A system card signed from the dashboard can now be saved and verified elsewhere.** The Storage
  tab signed the card and then discarded it. It now offers the signed card and the public key for
  download and shows the `nova verify-envelope` command that checks them.
  `POST /api/runs/{run_id}/export-system-card` answers with one more field, `public_key_pem`; the
  private key is never returned.
