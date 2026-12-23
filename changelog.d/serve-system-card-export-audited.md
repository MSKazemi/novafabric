---
section: Fixed
---

- **The dashboard server's system card export is now recorded in the dashboard audit log.**
  `POST /api/runs/{run_id}/export-system-card` signs with a server-held key and left no record. It
  now adds one `export_system_card` entry for each attempt that reaches it, whether the card was
  signed, refused or failed. The entry names the run and the outcome, and where the signing key was
  created if that request created it. It holds neither the card nor the key.
