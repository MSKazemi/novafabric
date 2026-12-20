---
section: Fixed
---

- **The ISO 42001 audit-period export names the capsules it leaves out.** A capsule with no
  usable `created_at` or manifest was dropped without a word. `iso42001-evidence.json` and
  the server response now list every one in `omitted_capsules`, and one warning gives the
  count.
